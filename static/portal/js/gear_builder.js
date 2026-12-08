"use strict";
(function mountBuilder(session = {}) {
  const publishedImageUrl = globalThis.window?.publishedImageUrl || (() => '');

  const page = document.querySelector(".gear-builder-page");
  if (!page) return;
  if (!session.signal && globalThis.window?.WowGearNavigation) return window.WowGearNavigation.start(mountBuilder);
  const {signal} = session;
  const isPtr = page.dataset.branch === "ptr";

  function branchUrl(url) {
    if (!isPtr) return url;
    const scoped = new URL(url, location.origin);
    scoped.searchParams.set("branch", "ptr");
    return scoped.toString();
  }

  const endpoints = {
    bootstrap: page.dataset.bootstrapUrl,
    catalog: page.dataset.catalogUrl,
    enhancements: page.dataset.enhancementsUrl,
    crafted: page.dataset.craftedUrl,
    share: page.dataset.shareUrl,
    simc: page.dataset.simcUrl,
    onlineLoadouts: page.dataset.onlineLoadoutsUrl,
    shortLinks: page.dataset.shortLinksUrl,
    shortLinkDetail: page.dataset.shortLinkDetailTemplate,
    ownedItems: page.dataset.ownedItemsUrl,
    assistant: isPtr ? null : page.dataset.assistantUrl,
  };
  const els = Object.fromEntries([
    "gear-class-select", "gear-spec-select", "gear-catalog-status", "gear-slot-list",
    "gear-equipped-count", "gear-mobile-count", "gear-browser-title", "gear-mode-equipment",
    "gear-mode-enhancement", "gear-mode-owned", "gear-equipment-browser", "gear-enhancement-browser", "gear-owned-browser", "gear-owned-list",
    "gear-search-input", "gear-source-filter", "gear-quick-filters", "gear-candidate-list", "gear-load-more",
    "gear-embellishment-list", "gear-gem-section", "gear-gem-list", "gear-enchant-list", "gear-socket-summary",
    "gear-add-socket-option", "gear-add-socket", "gear-add-socket-copy", "gear-stats-context",
    "gear-detail-panel", "gear-detail-content", "gear-detail-close", "gear-stat-grid",
    "gear-effect-list", "gear-save-status", "gear-import-simc", "gear-copy-simc", "gear-copy-share", "gear-clear",
    "gear-save-online", "gear-copy-short-share", "gear-online-dialog", "gear-online-name", "gear-online-submit",
    "gear-online-message", "gear-online-list",
    "gear-loadout-manager", "gear-save-loadout", "gear-loadout-toggle", "gear-loadout-count",
    "gear-loadout-panel", "gear-loadout-summary", "gear-loadout-close", "gear-loadout-save-form",
    "gear-loadout-name", "gear-loadout-submit", "gear-loadout-list",
    "gear-action-manager", "gear-actions-toggle", "gear-actions-panel",
    "gear-simc-dialog", "gear-simc-input", "gear-simc-submit", "gear-simc-message", "gear-toast-root",
    "gear-open-assistant",
    "gear-view-editor", "gear-view-preview", "gear-preview", "gear-preview-left", "gear-preview-right",
    "gear-preview-season", "gear-preview-count", "gear-preview-spec-icon", "gear-preview-spec-fallback", "gear-preview-class",
    "gear-preview-spec", "gear-preview-item-level", "gear-preview-progress-bar", "gear-preview-progress-copy",
    "gear-preview-stats", "gear-preview-effects",
  ].map((id) => [id.replace(/^gear-/, "").replaceAll("-", "_"), document.getElementById(id)]));

  const STAT_LABELS = {
    strength: "力量", agility: "敏捷", intellect: "智力", stamina: "耐力", armor: "护甲",
    bonus_armor: "额外护甲", crit: "暴击", haste: "急速", mastery: "精通", versatility: "全能",
    leech: "吸血", avoidance: "闪避", speed: "速度", weapon_dps: "武器秒伤",
    min_damage: "最低伤害", max_damage: "最高伤害",
  };
  const SUMMARY_STATS = ["crit", "haste", "mastery", "versatility"];
  const STAT_ORDER = [
    "strength", "agility", "intellect", "stamina", "armor", "bonus_armor", ...SUMMARY_STATS,
    "leech", "avoidance", "speed", "weapon_dps", "min_damage", "max_damage",
  ];
  const STAT_COLORS = {
    strength: "#cf2f2f", agility: "#1e9a50", intellect: "#3978d9", stamina: "#7d59c4",
    crit: "#ed7b2d", haste: "#24a7bd", mastery: "#7c3aed", versatility: "#c59d28",
  };
  const SECONDARY_STATS = new Set(SUMMARY_STATS);
  const SHARE_FORMAT_VERSION = 4;
  const LOADOUT_LIBRARY_KEY = isPtr ? "wowdaily:gear-builder:ptr-12.2:loadouts:v1" : "wowdaily:gear-builder:loadouts:v1";
  const MAX_SAVED_LOADOUTS = 30;
  const BASE_SECONDARY_PERCENTAGES = Object.freeze({
    crit: 5,
    mastery: 8,
  });
  const ADDITIONAL_SOCKET_SLOTS = new Set(["head", "wrists", "waist"]);
  const PREVIEW_LEFT_SLOTS = ["head", "neck", "shoulders", "back", "chest", "wrists", "hands", "waist"];

  const SIMC_CRAFTED_STAT_IDS = Object.freeze({crit: 40, haste: 49, mastery: 32, versatility: 36});

  let bootstrap = null;
  let candidates = [];
  let candidateTotal = 0;
  let candidatePage = 1;
  let candidateLoading = false;
  let candidateRequestId = 0;
  let candidateSlot = "";
  let candidateGeneration = "";
  let candidatePreparing = false;
  let candidateError = "";
  let candidateRetryTimer = 0;
  let candidateRetryCount = 0;
  const readCatalog = globalThis.window?.WowGearCatalog?.createLoader(url => requestJson(url), isPtr ? {ttlMs: 0} : {});
  const readEnhancements = globalThis.window?.WowGearCatalog?.createLoader(url => requestJson(url), {kind: "enhancements", ...(isPtr ? {ttlMs: 0} : {})});
  let enhancementRequestId = 0;
  let enhancementRetryTimer = 0;
  let enhancementRetryCount = 0;
  let searchTimer = 0;
  let enhancementGroups = {embellishments: [], gems: [], enchants: []};
  let savedLoadouts = [];
  let onlineLoadouts = [];
  let ownedItems = [];
  let state = freshState();

  function freshState() {
    return {
      version: 1,
      className: "Warrior",
      specName: "Fury",
      batchKey: "",
      selectedSlot: "head",
      mode: "equipment",
      viewMode: "editor",
      mobileView: "browser",
      equipment: {},
      lockedSlots: [],
    };
  }

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>'"]/g, (character) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
    })[character]);
  }

  function number(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }

  function formatNumber(value) {
    const parsed = number(value);
    return Number.isInteger(parsed)
      ? new Intl.NumberFormat("zh-CN").format(parsed)
      : new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 2}).format(parsed);
  }

  function iconMarkup(item, className = "gear-item-icon") {
    return item?.icon_url
      ? `<img class="${className}" src="${escapeHtml(publishedImageUrl(item.icon_url))}" alt="" loading="lazy">`
      : `<span class="${className} gear-slot-placeholder" aria-hidden="true">◇</span>`;
  }

  function tooltipLineIdentity(line) {
    return String(line || "").normalize("NFKC").trim()
      .replace(/^(?:装备|使用)\s*[:：]\s*/, "")
      .replace(/\s+/g, "")
      .replace(/[。.!！]+$/, "")
      .toLowerCase();
  }

  function isStandaloneTooltipStatLine(line) {
    const statName = "(?:额外护甲|最低伤害|最高伤害|武器秒伤|力量|敏捷|智力|耐力|护甲|暴击|急速|精通|全能|吸血|闪避|躲闪|速度)";
    const pattern = new RegExp(
      `^[+＋]?\\s*[\\d,.，]+\\s*(?:点\\s*)?(?:\\[?\\s*${statName}(?:\\s*(?:or|或|/|、)\\s*${statName})*\\s*\\]?)$`,
      "i",
    );
    return pattern.test(String(line || "").normalize("NFKC").trim());
  }

  function isRedundantDescriptionLine(line, variant) {
    const normalized = String(line || "").normalize("NFKC").trim();
    if (variant?.item_level && /^物品等级\s*[\d,.，]+$/.test(normalized)) return true;
    return Object.keys(variant?.stats || {}).length > 0 && isStandaloneTooltipStatLine(normalized);
  }

  function variantEffectDescriptions(item, variant) {
    const effects = (variant?.effects || []).map(effectText).filter(Boolean);
    if (effects.length) return effects;
    if (item?.text_schema_version >= 2 || variant?.text_schema_version >= 2) return [];
    if (["drop_equipment", "crafted_equipment"].includes(variant?.type)) return [];
    return item?.description ? [item.description] : [];
  }

  function tooltipText(item, variant) {
    if (variant?.type === "embellishment") return embellishmentDescription(variant);
    if (variant?.type === "gem" && !(variant.text_schema_version >= 2)) return gemDescription(item, variant);
    let canonicalTooltip = String(variant?.tooltip || "").trim();
    if (variant?.track_label && variant?.track_rank && variant?.track_max_rank) {
      // 基础物品原文可能保留低档位；显示等级服从后端当前变体，不改动来源原文。
      canonicalTooltip = canonicalTooltip.replace(/^(?:升级|Upgrade(?: Level)?)\s*[:：][^\n]*$/gmi,
        () => `升级：${variant.track_label} ${variant.track_rank}/${variant.track_max_rank}`);
    }
    if (canonicalTooltip) {
      const numberedRaidSource = variantSources(variant).some((row) => raidBossNumber(row));
      if (!numberedRaidSource) return canonicalTooltip;
      const lines = canonicalTooltip.split("\n").filter((line) => !/^来源\s*[:：]/.test(line.trim()));
      lines.push(`来源：${sourceText(variant).replaceAll("\n", "；")}`);
      return lines.join("\n");
    }
    const values = [];
    if (variant?.item_level) values.push(`物品等级 ${variant.item_level}`);
    const info = variant?.data_branch === "ptr" && variant.key?.startsWith("ptr-mplus:") ? variant.equipment_info : null;
    const stats = {...variant?.stats};
    if (info?.damage_school && stats.min_damage && stats.max_damage) {
      const school = {untyped: "伤害", shadow: "暗影伤害"}[info.damage_school];
      if (school) {
        values.push(`${formatNumber(stats.min_damage)}–${formatNumber(stats.max_damage)} ${school}`);
        delete stats.min_damage;
        delete stats.max_damage;
      }
    }
    if (info?.weapon_speed) values.push(`攻击速度：${Number(info.weapon_speed).toFixed(2)}`);
    if (info?.block) values.push(`格挡：${formatNumber(info.block)}`);
    sortedStatEntries(stats).forEach(([key, value]) => values.push(`+${formatNumber(value)} ${STAT_LABELS[key] || key}`));
    variantEffectDescriptions(item, variant).forEach((description) => {
      values.push(String(description).replace(/\r\n?/g, "\n").split("\n")
        .filter((line) => !isRedundantDescriptionLine(line, variant)).join("\n"));
    });
    if (variantSources(variant).some((row) => raidBossNumber(row))) {
      values.push(`来源：${sourceText(variant).replaceAll("\n", "；")}`);
    }
    const seen = new Set();
    return values.flatMap((value) => String(value || "").replace(/\r\n?/g, "\n").split("\n"))
      .map((line) => line.trim()).filter((line) => {
        if (!line) return false;
        const identity = tooltipLineIdentity(line);
        if (seen.has(identity)) return false;
        seen.add(identity);
        return true;
      }).join("\n");
  }

  function statOrder(key) {
    const index = STAT_ORDER.indexOf(key);
    return index < 0 ? STAT_ORDER.length : index;
  }

  function sortedStatEntries(stats) {
    return Object.entries(stats || {}).sort(([left], [right]) => statOrder(left) - statOrder(right));
  }

  function tooltipAttrs(item, variant) {
    const text = tooltipText(item, variant);
    return text
      ? ` tabindex="0" data-wow-item-tooltip="${escapeHtml(text)}" data-wow-item-tooltip-name="${escapeHtml(item?.name || "物品")}"`
      : "";
  }

  function effectText(effect) {
    if (typeof effect === "string") return effect;
    return effect?.description_zh || effect?.description || effect?.name_zh || effect?.name || "";
  }

  function variantSources(variant) {
    return globalThis.WowGearSources.variantSources(variant, bootstrap);
  }

  function sourceText(variant) {
    return globalThis.WowGearSources.sourceText(variant, bootstrap);
  }

  function raidBossNumber(source) {
    return globalThis.WowGearSources.raidBossNumber(source, bootstrap);
  }

  function shortSourceText(variant) {
    return globalThis.WowGearSources.shortSourceText(variant, bootstrap);
  }

  function sourceMarkup(variant) {
    return sourceText(variant).split("\n").map((line) => `<span>${escapeHtml(line)}</span>`).join("");
  }

  function statMarkup(stats, limit = 4) {
    const rows = sortedStatEntries(stats).filter(([key, value]) => SECONDARY_STATS.has(key) && number(value)).slice(0, limit);
    return rows.length
      ? rows.map(([key, value]) => `<span>${escapeHtml(STAT_LABELS[key] || key)} ${formatNumber(value)}</span>`).join("")
      : "<span>无常驻绿字</span>";
  }

  function variantLabel(variant) {
    if (!variant) return "未知变体";
    if (variant.track === "fabled") return `异闻 · ${variant.item_level || "-"}`;
    if (variant.type === "crafted_equipment") {
      return `制造 ${variant.crafting_quality ? `${variant.crafting_quality}星` : ""} · ${variant.item_level}${variant.metadata?.venomstone ? " · 晋升毒液石" : ""}`;
    }
    const rank = variant.track_rank ? ` ${variant.track_rank}/${variant.track_max_rank || variant.track_rank}` : "";
    return `${variant.track_label || variant.track || "装备"}${rank} · ${variant.item_level || "-"}${variant.metadata?.venomstone ? " · 晋升毒液石" : ""}`;
  }

  function storageKey(className = state.className, specName = state.specName) {
    return `wowdaily:gear-builder:${isPtr ? "ptr-12.2:" : ""}v1:${className}:${specName}`;
  }

  function compactItem(item) {
    if (!item) return null;
    return {
      item_id: item.item_id,
      name: item.name,
      name_en: item.name_en || "",
      description: item.description || "",
      text_schema_version: item.text_schema_version || 0,
      icon: item.icon || "",
      icon_url: item.icon_url || "",
      quality: item.quality || 0,
      slot: item.slot || "",
      armor_type: item.armor_type || "",
      weapon_type: item.weapon_type || "",
      unique_group: item.unique_group || "",
      simc_token: item.simc_token || "",
      enchantment_id: Number(item.enchantment_id || 0),
    };
  }

  function equipmentSlots() {
    return bootstrap?.slots || [];
  }

  function canonicalSlot(value) {
    const slot = String(value || "");
    const target = bootstrap?.slot_aliases?.[slot];
    return target && equipmentSlots().some((row) => row.key === target) ? target : slot;
  }

  function sameStoredValue(left, right) {
    if (left === right) return true;
    if (!left || !right || typeof left !== "object" || typeof right !== "object" || Array.isArray(left) !== Array.isArray(right)) return false;
    const keys = Object.keys(left);
    return keys.length === Object.keys(right).length
      && keys.every((key) => Object.hasOwn(right, key) && sameStoredValue(left[key], right[key]));
  }

  function normalizeEquipment(equipment) {
    const rows = equipment && typeof equipment === "object" ? equipment : {};
    const normalized = Object.create(null);
    const origins = Object.create(null);
    for (const [slot, entry] of Object.entries(rows)) {
      const key = canonicalSlot(slot);
      // Neither an explicit null nor a second item proves which historical edit
      // was intended. Only identical facts may be deduplicated without data loss.
      if (Object.hasOwn(normalized, key) && !sameStoredValue(normalized[key], entry)) {
        throw new Error(`装备槽位 ${origins[key]} / ${slot} 存在冲突，已保留原配装，请先核对原始数据。`);
      }
      normalized[key] = entry;
      origins[key] = slot;
    }
    return normalized;
  }

  function equippedEntries(currentState = state) {
    const equipment = normalizeEquipment(currentState.equipment);
    return equipmentSlots().map(({key}) => [key, equipment[key]]).filter(([, entry]) => entry?.item);
  }

  function unsupportedEquipmentSlots() {
    const keys = new Set(equipmentSlots().map((slot) => slot.key));
    return Object.entries(state.equipment).filter(([slot, entry]) => entry?.item && !keys.has(slot)).map(([slot]) => slot);
  }

  function normalizeState(raw) {
    const next = freshState();
    if (!raw || typeof raw !== "object") return next;
    next.className = String(raw.className || next.className);
    next.specName = String(raw.specName || next.specName);
    next.batchKey = String(raw.batchKey || "");
    next.selectedSlot = canonicalSlot(raw.selectedSlot || next.selectedSlot);
    next.mode = raw.mode === "enhancement" || (raw.mode === "owned" && els.mode_owned) ? raw.mode : "equipment";
    next.viewMode = raw.viewMode === "preview" ? "preview" : "editor";
    next.mobileView = ["slots", "browser", "stats"].includes(raw.mobileView) ? raw.mobileView : "browser";
    next.equipment = normalizeEquipment(raw.equipment);
    next.snapshotSlots = [...new Set((Array.isArray(raw.snapshotSlots) ? raw.snapshotSlots : []).map(canonicalSlot))];
    next.lockedSlots = [...new Set((Array.isArray(raw.lockedSlots) ? raw.lockedSlots : [])
      .filter((slot) => typeof slot === "string" && slot).map(canonicalSlot))];
    // Metadata may not be available yet: preserve aliases until it can resolve them.
    if (bootstrap?.slots) {
      const keys = new Set(equipmentSlots().map((slot) => slot.key));
      next.lockedSlots = next.lockedSlots.filter((slot) => keys.has(slot) || Object.hasOwn(next.equipment, slot));
      if (!keys.has(next.selectedSlot)) next.selectedSlot = equipmentSlots()[0]?.key || next.selectedSlot;
    }
    return next;
  }

  function loadStored(className, specName) {
    const stored = localStorage.getItem(storageKey(className, specName));
    if (!stored) return normalizeState(null);
    // An unreadable/conflicting draft is not an empty draft. Propagate failure so
    // startup cannot overwrite the only remaining copy with freshState().
    const raw = JSON.parse(stored);
    if (!raw || typeof raw !== "object" || Array.isArray(raw) || !raw.equipment || typeof raw.equipment !== "object" || Array.isArray(raw.equipment)) {
      throw new Error("浏览器配装格式无效，已保留原始数据。");
    }
    return normalizeState(raw);
  }

  async function refreshState(currentState) {
    const normalized = normalizeState(currentState);
    // Strictness is page-local: other consumers of WowGearState retain their
    // existing refresh contract. Validate before the shared helper can merge.
    const strictRequest = async (url, options) => {
      const request = {...JSON.parse(options.body), strict: true};
      const response = await requestJson(url, {...options, body: JSON.stringify(request)});
      assertCompleteResolution(request.e, response, request.v);
      return response;
    };
    const refreshed = await WowGearState.refresh({...normalized, equipment: Object.fromEntries(equippedEntries(normalized))}, strictRequest);
    const equipment = {...normalized.equipment, ...refreshed.equipment};
    if (refreshed.batchKey !== normalized.batchKey) {
      for (const [slot, entry] of Object.entries(equipment)) {
        if (entry && entry === normalized.equipment[slot]) equipment[slot] = withBatchOrigin(entry, normalized.batchKey);
      }
    }
    return normalizeState({...refreshed, equipment});
  }

  let refreshSequence = 0;
  async function refreshCurrentState() {
    // Without a PTR catalog the local snapshot is authoritative; even an empty
    // resolution must not normalize and persist it on mount or visibilitychange.
    if (isPtr && !bootstrap?.catalog?.available) return;
    const sequence = ++refreshSequence;
    const original = JSON.stringify(state);
    try {
      const refreshed = await refreshState(state);
      // 用户可能已切换专精、换装或清空；迟到的响应不能覆盖新操作。
      if (sequence !== refreshSequence || JSON.stringify(state) !== original) return;
      state = refreshed;
      persist(); renderAll();
    } catch (error) {
      if (sequence !== refreshSequence || JSON.stringify(state) !== original) return;
      state = normalizeState({...state, snapshotSlots: Object.keys(state.equipment)});
      toast(`装备资料刷新失败，已保留当前配装：${error.message}`, true);
    }
  }

  function equipmentComponents(entry) {
    return entry ? [entry, entry.embellishment, ...(entry.gems || []), entry.enchant].filter(Boolean) : [];
  }

  function withBatchOrigin(entry, batchKey) {
    const snapshot = structuredClone(entry);
    if (batchKey) equipmentComponents(snapshot).forEach((component) => {
      if (component.variant && !Object.hasOwn(component.variant, "batch_key")) component.variant.batch_key = batchKey;
    });
    return snapshot;
  }

  let restorationError = "";

  function requireRestoredState() {
    if (restorationError) throw new Error(`配装尚未完整恢复，未保存或复制：${restorationError}`);
  }

  function persist() {
    if (signal?.aborted) return;
    requireRestoredState();
    state = normalizeState(state);
    // Never relabel old identities merely because the catalog advanced. Move
    // the common batch only when every retained component has the same origin.
    const batches = new Set(Object.values(state.equipment).flatMap(equipmentComponents)
      .map((component) => component.variant?.batch_key || state.batchKey).filter(Boolean));
    state.batchKey = batches.size === 1 ? [...batches][0] : state.batchKey || bootstrap?.catalog?.batch_key || "";
    session.remember?.(state.className, state.specName);
    localStorage.setItem(storageKey(), JSON.stringify(state));
    els.save_status.textContent = `已保存到浏览器 · ${new Date().toLocaleTimeString("zh-CN", {hour: "2-digit", minute: "2-digit"})}`;
  }

  function toast(message, error = false) {
    if (signal?.aborted) return;
    const node = document.createElement("div");
    node.className = `gear-toast${error ? " is-error" : ""}`;
    node.textContent = message;
    els.toast_root.append(node);
    window.setTimeout(() => node.remove(), 3200);
  }

  async function requestJson(url, options = {}) {
    signal?.throwIfAborted();
    // Use this mount’s branch, never the live URL after a tab switch.
    const response = await fetch(branchUrl(url), {signal, headers: {"Accept": "application/json", ...(options.headers || {})}, ...options});
    let payload = {};
    try { payload = await response.json(); } catch (_error) { /* 使用统一错误 */ }
    signal?.throwIfAborted();
    if (!response.ok || payload.success === false) throw new Error(payload.error || `请求失败（${response.status}）`);
    return payload;
  }

  function csrfHeaders() {
    const token = document.querySelector('input[name="csrfmiddlewaretoken"]')?.value || "";
    return token ? {"X-CSRFToken": token} : {};
  }

  function selectedEntry() {
    return state.equipment[state.selectedSlot] || null;
  }

  function isSlotLocked(slot = state.selectedSlot) {
    return state.lockedSlots.includes(canonicalSlot(slot));
  }

  function blockLockedSlot(slot = state.selectedSlot) {
    if (!isSlotLocked(slot)) return false;
    toast(`${slotLabel(slot)}已锁定，请先解锁后再修改。`, true);
    return true;
  }

  function syncSlotLocks() {
    const locked = isSlotLocked();
    els.detail_content.querySelectorAll('select, [data-remove-item], [data-remove-enhancement]').forEach((control) => { control.disabled = locked; });
    els.enhancement_browser.querySelectorAll('input[type="checkbox"]').forEach((control) => { control.disabled = locked; });
  }

  function toggleSlotLock(slot) {
    slot = canonicalSlot(slot);
    if (!equipmentSlots().some((row) => row.key === slot)) return;
    state.lockedSlots = isSlotLocked(slot) ? state.lockedSlots.filter((key) => key !== slot) : [...state.lockedSlots, slot];
    // 保存快照，避免锁定前发出的异步制造解析改写已锁定部位。
    if (isSlotLocked(slot) && state.equipment[slot]) state.equipment[slot] = structuredClone(state.equipment[slot]);
    persist();
    renderAll();
    syncSlotLocks();
    els.slot_list.querySelector(`[data-toggle-slot-lock="${slot}"]`)?.focus();
  }

  function replaceLoadout(next) {
    state = normalizeState(next);
    restorationError = "";
  }

  function confirmLoadoutReplacement(record) {
    return window.confirm(`载入配装“${record.name}”？\n将覆盖当前正在编辑的方案（包括锁定部位），未保存的修改会丢失。\n已保存的配装不受影响。`);
  }

  function slotFamily(slot = state.selectedSlot) {
    return bootstrap?.slots?.find((row) => row.key === slot)?.family || slot;
  }

  function socketRule(slot = state.selectedSlot) {
    const family = slotFamily(slot);
    if (!ADDITIONAL_SOCKET_SLOTS.has(family)) return null;
    return (bootstrap?.rules?.socket_additions || []).find((row) => row.slot === slot || row.slot === family) || null;
  }

  function socketCapacity(entry = selectedEntry()) {
    if (!entry) return 0;
    const nativeCount = Number(entry.variant?.socket_count || 0);
    return nativeCount + (entry.addedSocket ? Number(socketRule()?.max_additional || 0) : 0);
  }

  function primaryStatKey() {
    const identity = `${state.className}:${state.specName}`;
    const intellect = new Set([
      "Paladin:Holy", "Priest:Discipline", "Priest:Holy", "Priest:Shadow",
      "Shaman:Elemental", "Shaman:Restoration", "Mage:Arcane", "Mage:Fire", "Mage:Frost",
      "Warlock:Affliction", "Warlock:Demonology", "Warlock:Destruction", "Monk:Mistweaver",
      "Druid:Balance", "Druid:Restoration", "Evoker:Devastation", "Evoker:Preservation", "Evoker:Augmentation",
    ]);
    const agility = new Set([
      "Hunter", "Rogue", "DemonHunter", "Shaman:Enhancement", "Monk:Brewmaster",
      "Monk:Windwalker", "Druid:Feral", "Druid:Guardian",
    ]);
    if (intellect.has(identity)) return "intellect";
    if (agility.has(state.className) || agility.has(identity)) return "agility";
    return "strength";
  }

  function equippedCount() {
    return equippedEntries().length;
  }

  function classPayload() {
    return bootstrap?.classes?.find((row) => row.key === state.className) || bootstrap?.classes?.[0];
  }

  function specPayload() {
    const currentClass = classPayload();
    return currentClass?.specs?.find((row) => row.key === state.specName) || currentClass?.specs?.[0];
  }

  function syncSelectors() {
    els.class_select.innerHTML = (bootstrap?.classes || []).map((row) => `<option value="${escapeHtml(row.key)}">${escapeHtml(row.name)}</option>`).join("");
    if (!bootstrap?.classes?.some((row) => row.key === state.className)) state.className = bootstrap?.classes?.[0]?.key || "Warrior";
    els.class_select.value = state.className;
    const currentClass = classPayload();
    els.spec_select.innerHTML = (currentClass?.specs || []).map((row) => `<option value="${escapeHtml(row.key)}">${escapeHtml(row.name)}</option>`).join("");
    if (!currentClass?.specs?.some((row) => row.key === state.specName)) state.specName = currentClass?.specs?.[0]?.key || "";
    els.spec_select.value = state.specName;
  }

  function renderCatalogStatus() {
    const catalog = bootstrap?.catalog || {};
    els.catalog_status.classList.toggle("is-ready", Boolean(catalog.available));
    els.catalog_status.classList.toggle("is-error", !catalog.available);
    els.catalog_status.textContent = catalog.available
      ? `${catalog.season?.name || "当前赛季"} · ${catalog.game_build || "正式服"}`
      : isPtr ? "当前 12.2 PTR 装备目录尚未同步" : "装备目录尚未同步";
  }

  function compactNames(rows) {
    const counts = new Map();
    (rows || []).forEach((row) => {
      const name = row?.item?.name;
      if (name) counts.set(name, (counts.get(name) || 0) + 1);
    });
    return [...counts].map(([name, count]) => `${name}${count > 1 ? `×${count}` : ""}`).join("、");
  }

  function enhancementLines(entry) {
    if (!entry) return [];
    const parts = [];
    if (entry.embellishment?.item?.name) parts.push(`美化：${entry.embellishment.item.name}`);
    const gems = compactNames(entry.gems);
    if (gems) parts.push(`宝石：${gems}`);
    if (entry.enchant?.item?.name) parts.push(`附魔：${entry.enchant.item.name}`);
    return parts;
  }

  function enhancementSummary(entry) {
    return enhancementLines(entry).join(" · ");
  }

  function renderSlots() {
    els.slot_list.innerHTML = (bootstrap?.slots || []).map((slot) => {
      const entry = state.equipment[slot.key];
      const item = entry?.item;
      const active = slot.key === state.selectedSlot;
      const enhancements = enhancementSummary(entry);
      const source = item ? sourceText(entry.variant).replaceAll("\n", "；") : "";
      const shortSource = item ? shortSourceText(entry.variant) : "";
      const locked = isSlotLocked(slot.key);
      const lockLabel = `${locked ? "解锁" : "锁定"}${slot.label}`;
      return `<div class="gear-slot-row${active ? " is-active" : ""}${item ? "" : " is-empty"}${locked ? " is-locked" : ""}" role="option" aria-selected="${active}"><button type="button" class="gear-slot-select" data-slot="${escapeHtml(slot.key)}">
        ${item ? iconMarkup(item, "gear-slot-icon") : '<span class="gear-slot-placeholder" aria-hidden="true">◇</span>'}
        <span class="gear-slot-copy"><span class="gear-slot-label">${escapeHtml(slot.label)}</span><span class="gear-slot-item">${escapeHtml(item?.name || "未选择")}</span>${source ? `<small class="gear-slot-source" title="${escapeHtml(source)}">${escapeHtml(shortSource)}</small>` : ""}${enhancements ? `<small class="gear-slot-enhancements" title="${escapeHtml(enhancements)}">${escapeHtml(enhancements)}</small>` : ""}</span>
        <span class="gear-slot-level">${entry?.variant?.item_level || entry?.itemLevel || ""}</span>
      </button><button type="button" class="gear-slot-lock" data-toggle-slot-lock="${escapeHtml(slot.key)}" aria-label="${escapeHtml(lockLabel)}" title="${escapeHtml(lockLabel)}" aria-pressed="${locked}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="5" y="10" width="14" height="11" rx="2"/><path d="${locked ? 'M8 10V7a4 4 0 0 1 8 0v3' : 'M8 10V7a4 4 0 0 1 7.5-2'}"/><path d="M12 14v3"/></svg></button></div>`;
    }).join("");
    const count = equippedCount();
    els.equipped_count.textContent = `${count}/${equipmentSlots().length}`;
    els.mobile_count.textContent = `${count}/${equipmentSlots().length}`;
    const label = bootstrap?.slots?.find((slot) => slot.key === state.selectedSlot)?.label || state.selectedSlot;
    els.browser_title.textContent = `${label} · ${selectedEntry()?.item?.name || "未选择"}`;
  }

  function selectTab(button, selected) {
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
  }

  function renderMode() {
    const enhancement = state.mode === "enhancement";
    const owned = state.mode === "owned" && Boolean(els.mode_owned);
    selectTab(els.mode_equipment, !enhancement && !owned);
    selectTab(els.mode_enhancement, enhancement);
    if (els.mode_owned) {
      selectTab(els.mode_owned, owned);
    }
    els.equipment_browser.hidden = enhancement || owned;
    els.enhancement_browser.hidden = !enhancement;
    if (enhancement) { closeDetail(); renderSocketOptions(); }
    if (els.owned_browser) els.owned_browser.hidden = !owned;
  }

  function renderCandidates() {
    if ((candidatePreparing || candidateError) && !candidates.length) {
      els.candidate_list.innerHTML = `<div class="gear-loading-state">${escapeHtml(candidateError || "装备目录正在准备，请稍候…")}</div>`;
      els.load_more.hidden = true;
      return;
    }
    if (candidateLoading && !candidates.length) {
      els.candidate_list.innerHTML = '<div class="gear-loading-state">正在读取当前槽位的装备…</div>';
      return;
    }
    if (!bootstrap?.catalog?.available) {
      els.candidate_list.innerHTML = '<div class="gear-empty-state"><div><strong>装备目录尚未就绪</strong>请先运行装备目录同步命令并激活通过审计的批次。</div></div>';
      els.load_more.hidden = true;
      return;
    }
    if (!candidates.length) {
      els.candidate_list.innerHTML = '<div class="gear-empty-state"><div><strong>没有匹配装备</strong>尝试清空搜索词、切换来源或取消隐藏条件。</div></div>';
      els.load_more.hidden = true;
      return;
    }
    const current = selectedEntry();
    els.candidate_list.innerHTML = candidates.map((item) => {
      const variant = current?.item?.item_id === item.item_id
        ? item.variants.find((row) => row.id === current.variant?.id) || item.variants[0]
        : item.variants[0];
      const equipped = current?.item?.item_id === item.item_id && current?.variant?.id === variant?.id;
      const fabled = variant.track === "fabled";
      const fabledSubtitle = [
        variant.max_equipped === 1 ? "装备唯一" : "",
        variant.socket_count ? `${variant.socket_count} 插槽` : "",
      ].filter(Boolean).join(" · ");
      const subtitle = equipped ? "当前装备" : fabled ? fabledSubtitle || "异闻装备"
        : item.armor_type || item.weapon_type || (variant.type === "crafted_equipment" ? "制造装备" : "装备");
      const fabledStats = (variant.fabled_stats || []).map((stat) =>
        `<span class="gear-stat-fabled">${escapeHtml(stat.name_zh)} ${formatNumber(stat.amount)}</span>`).join("");
      return `<div class="gear-candidate-row${equipped ? " is-equipped" : ""}" role="button"${equipped ? ' aria-current="true"' : ""} data-select-item="${item.item_id}" data-variant-id="${variant.id}" data-candidate-slot="${escapeHtml(candidateSlot)}"${tooltipAttrs(item, variant)}>
        <div class="gear-candidate-name">${iconMarkup(item)}<span class="gear-candidate-copy"><strong class="gear-candidate-title">${escapeHtml(item.name)}</strong><small class="gear-candidate-subtitle">${escapeHtml(subtitle)}</small></span></div>
        <div class="gear-candidate-level">${variant.item_level || "-"}</div>
        <div class="gear-track gear-track--${escapeHtml(variant.track || "crafted")}">${escapeHtml(variant.type === "crafted_equipment" ? `制造 ${variant.crafting_quality || ""}星` : `${variant.track_label || variant.track || "-"} ${variant.track_rank ? `${variant.track_rank}/${variant.track_max_rank}` : ""}`)}</div>
        <div class="gear-source-copy">${sourceMarkup(variant)}</div>
        <div class="gear-candidate-tail"><div class="gear-stat-copy">${statMarkup(variant.stats)}${fabledStats}</div>${endpoints.ownedItems ? `<div class="gear-candidate-actions"><button type="button" class="gear-owned-add" data-add-owned="${item.item_id}" data-owned-variant-id="${variant.id}" aria-label="将${escapeHtml(item.name)}加入备选" title="加入辅助配装备选；再次加入会增加数量"><span class="gear-owned-add-icon" aria-hidden="true">＋</span><span class="gear-owned-add-label">加入备选</span></button></div>` : ""}</div>
      </div>`;
    }).join("");
    els.load_more.hidden = candidates.length >= candidateTotal;
    els.load_more.textContent = candidateLoading ? "加载中…" : `加载更多（${candidates.length}/${candidateTotal}）`;
  }

  function renderOwnedItems() {
    if (!els.owned_list) return;
    if (!ownedItems.length) {
      els.owned_list.innerHTML = '<div class="gear-empty-state"><div><strong>当前槽位没有备选装备</strong>可在装备候选行点击“加入备选”，或通过 SimC 导入背包装备。</div></div>';
      return;
    }
    els.owned_list.innerHTML = ownedItems.map((row) => {
      const item = row.item || {item_id: row.item_id, name: row.name};
      const variant = row.variant;
      return `<div class="gear-owned-row${variant ? "" : " is-external"}" role="button" tabindex="0" data-equip-owned="${row.id}"${variant ? tooltipAttrs(item, variant) : ""}>
        <span class="gear-candidate-name">${iconMarkup(item)}<span class="gear-candidate-copy"><strong class="gear-candidate-title">${escapeHtml(row.name)}</strong><small class="gear-candidate-subtitle">${escapeHtml(row.slot_label)} · ${row.item_level || "未知装等"}${row.quantity > 1 ? ` · ×${row.quantity}` : ""}</small></span></span>
        <button type="button" class="gear-owned-remove" data-remove-owned="${row.id}">移除</button>
      </div>`;
    }).join("");
  }

  async function loadOwnedItems() {
    if (!endpoints.ownedItems || !els.owned_list) return;
    els.owned_list.innerHTML = '<div class="gear-loading-state">正在读取备选装备…</div>';
    try {
      const params = new URLSearchParams({class: state.className, spec: state.specName, slot: state.selectedSlot});
      const payload = await requestJson(`${endpoints.ownedItems}?${params}`);
      ownedItems = payload.items || [];
      renderOwnedItems();
    } catch (error) {
      els.owned_list.innerHTML = `<div class="gear-empty-state"><div><strong>备选装备读取失败</strong>${escapeHtml(error.message)}</div></div>`;
    }
  }

  async function loadActiveBrowser() {
    if (state.mode === "enhancement") return loadEnhancements();
    if (state.mode === "owned") return loadOwnedItems();
    return loadCandidates(true);
  }

  async function saveCandidateAsOwned(item, variant, button = null) {
    if (button?.disabled) return;
    if (button) {
      button.disabled = true;
      button.classList.add("is-saving");
      button.setAttribute("aria-label", `正在将${item.name}加入备选`);
    }
    const payload = await requestJson(endpoints.ownedItems, {
      method: "POST", headers: {"Content-Type": "application/json", ...csrfHeaders()},
      body: JSON.stringify({variant_id: variant.id, item_id: item.item_id, slot: state.selectedSlot, item_level: variant.item_level, bonus_ids: variant.bonus_ids || [], source: "manual"}),
    });
    if (button) {
      button.classList.remove("is-saving");
      button.classList.add("is-added");
      button.disabled = false;
      button.querySelector(".gear-owned-add-icon").textContent = "✓";
      button.querySelector(".gear-owned-add-label").textContent = "已加入";
      button.setAttribute("aria-label", `${item.name}已加入备选；再次点击会增加数量`);
      window.setTimeout(() => {
        if (!button.isConnected) return;
        button.classList.remove("is-added");
        button.querySelector(".gear-owned-add-icon").textContent = "＋";
        button.querySelector(".gear-owned-add-label").textContent = "加入备选";
        button.setAttribute("aria-label", `将${item.name}加入备选`);
      }, 1800);
    }
    toast(payload.created ? `${item.name} 已加入辅助配装备选。` : `${item.name} 的备选数量已增加。`);
    if (state.mode === "owned") await loadOwnedItems();
  }

  async function loadCandidates(reset = true, retry = false) {
    if (!reset && candidateLoading) return;
    window.clearTimeout(candidateRetryTimer);
    if (!retry) candidateRetryCount = 0;
    candidatePreparing = false;
    candidateError = "";
    const requestId = reset ? ++candidateRequestId : candidateRequestId;
    const requestedSlot = state.selectedSlot;
    const requestedPage = reset ? 1 : candidatePage + 1;
    if (reset) {
      candidatePage = 1;
      candidates = [];
      candidateTotal = 0;
      candidateSlot = requestedSlot;
      candidateGeneration = "";
    }
    candidateLoading = true;
    renderCandidates();
    const params = new URLSearchParams({
      class: state.className,
      spec: state.specName,
      slot: requestedSlot,
      snapshot: "1",
      text_format: "1",
    });
    const source = els.source_filter.value;
    const query = els.search_input.value.trim();
    const excludedSources = [...els.quick_filters.querySelectorAll("[data-exclude-source]:checked")]
      .map((control) => control.dataset.excludeSource);
    const excludedStats = [...els.quick_filters.querySelectorAll("[data-exclude-stat]:checked")]
      .map((control) => control.dataset.excludeStat);
    try {
      const snapshot = await readCatalog(branchUrl(`${endpoints.catalog}?${params}`));
      if (requestId !== candidateRequestId) return;
      if (snapshot.snapshot?.state === "building") {
        candidatePreparing = true;
        if (++candidateRetryCount <= 20) {
          candidateRetryTimer = window.setTimeout(() => loadCandidates(true, true), 3000);
        } else {
          candidateError = "装备目录仍在准备，请稍后切换槽位或刷新页面重试。";
        }
        return;
      }
      const replacePage = reset || candidateGeneration !== snapshot.snapshot.generation;
      const responsePage = replacePage ? 1 : requestedPage;
      const payload = window.WowGearCatalog.filter(snapshot, {
        source, query, excludedSources, excludedStats, page: responsePage, pageSize: 60,
      });
      if (snapshot.catalog) {
        bootstrap.catalog = snapshot.catalog;
        renderCatalogStatus();
      }
      candidateSlot = requestedSlot;
      candidates = replacePage ? payload.items : candidates.concat(payload.items || []);
      candidatePage = responsePage;
      candidateGeneration = snapshot.snapshot.generation;
      candidateTotal = payload.total || 0;
      if ((!isPtr || bootstrap.catalog?.available) && refreshCachedEquipmentStats(payload.items || [])) {
        persist();
        renderAll();
      }
    } catch (error) {
      if (requestId !== candidateRequestId) return;
      if (reset) candidates = [];
      candidateError = error.message || "装备目录暂不可用，请稍后重试。";
      toast(error.message, true);
    } finally {
      if (requestId === candidateRequestId) {
        candidateLoading = false;
        renderCandidates();
        renderDetail();
      }
    }
  }

  function optionRow(item, kind) {
    const variant = item.variants?.[0];
    const entry = selectedEntry();
    const selectedCount = kind === "gem"
      ? (entry?.gems || []).filter((row) => Number(row.variant?.id) === Number(variant?.id)).length
      : Number(entry?.[kind]?.variant?.id) === Number(variant?.id) ? 1 : 0;
    const description = kind === "embellishment" ? embellishmentDescription(variant) : gemDescription(item, variant);
    const itemDescription = kind !== "embellishment" && item.text_schema_version >= 2 ? item.description : "";
    const control = `<input class="gear-option-check" type="checkbox" data-add-enhancement="${kind}" data-item-id="${item.item_id}" data-variant-id="${variant?.id || ""}"${selectedCount ? " checked" : ""}>`;
    const copy = `<span class="gear-option-copy"><strong class="gear-option-name">${escapeHtml(item.name)}${selectedCount > 1 ? ` ×${selectedCount}` : ""}</strong><small class="gear-option-stat">${escapeHtml(description)}</small>${itemDescription ? `<small class="gear-option-description">${escapeHtml(itemDescription)}</small>` : ""}</span>`;
    // 仅双槽装备已勾选的宝石补充数量控件，其他选项沿用原复选框布局。
    if (kind === "gem" && socketCapacity(entry) === 2 && selectedCount) {
      const availableCount = gemCountLimit(variant, entry);
      const quantity = `<select class="gear-gem-count" aria-label="${escapeHtml(item.name)}镶嵌数量" data-add-enhancement="gem" data-gem-count data-item-id="${item.item_id}" data-variant-id="${variant?.id || ""}"${isSlotLocked() ? " disabled" : ""}>${[1, 2].map((count) => `<option value="${count}"${count === selectedCount ? " selected" : ""}${count > availableCount ? " disabled" : ""}>${count} 颗</option>`).join("")}</select>`;
      return `<div class="gear-option-row gear-option-row--quantity"${tooltipAttrs(item, variant)}><label class="gear-gem-choice">${control}${copy}</label>${quantity}</div>`;
    }
    return `<label class="gear-option-row"${tooltipAttrs(item, variant)}>${control}${copy}</label>`;
  }

  function statMarkupText(stats) {
    return sortedStatEntries(stats).filter(([, value]) => number(value)).slice(0, 2)
      .map(([key, value]) => `${STAT_LABELS[key] || key} ${formatNumber(value)}`).join(" · ");
  }

  function embellishmentDescription(variant) {
    // 美化只展示结构化特效；制作说明和旧版完整 Tooltip 不能作为特效回退。
    const effects = (variant?.effects || []).map((effect) => effect?.description_zh || "")
      .map((text) => String(text).replace(/^提供下列属性\s*[:：]\s*/, "").trim()).filter(Boolean);
    return [...new Set(effects)].join("\n") || "特效数据待补全";
  }

  function cleanGemDescription(text, item) {
    let cleaned = String(text || "").normalize("NFKC").replace(/\r\n?/g, "\n")
      .replace(/(?:物品等级|Item Level)\s*:?\s*[\d,.]+/gi, "")
      .replace(/(?:最大叠加|最大堆叠|Max(?:imum)? Stack(?: Size)?)\s*:?\s*[\d,]+/gi, "")
      .replace(/(?:售价|Sell Price)\s*:?\s*(?:[\d,.]+\s*(?:金币?|银币?|铜币?|gold|silver|copper)?\s*)+/gi, "")
      .trim();
    const names = [item?.name, item?.name_zh].filter(Boolean).map((name) => String(name).normalize("NFKC"));
    for (const name of names) {
      if (cleaned === name || (cleaned.startsWith(name) && /^\s/.test(cleaned.slice(name.length)))) {
        cleaned = cleaned.slice(name.length).trim();
      }
    }
    // 宝石分类一般位于说明开头，也是物品名称的后缀；不删除效果正文中的同名词。
    const category = cleaned.match(/^[\p{L}]+(?=\s|$)/u)?.[0];
    if (category && (category === "PvP" || names.some((name) => name.endsWith(category)))) {
      cleaned = cleaned.slice(category.length).trim();
    }
    return cleaned.replace(/(?:使用|装备|效果|被动|Use|Equip|Effect|Passive)\s*:\s*(?=$|\n)/gi, "").trim();
  }

  function gemDescription(item, variant) {
    const stats = sortedStatEntries(variant?.stats).filter(([, value]) => number(value));
    const seen = new Set();
    const descriptions = variantEffectDescriptions(item, variant)
      .flatMap((text) => cleanGemDescription(text, item).split(/\n|\s+[·/]\s+|[；;，,](?!\d)/))
      .map((line) => line.trim()).filter((line) => {
        if (!line || /^(?:物品等级|来源)\s*[:：\d]/.test(line)) return false;
        const identity = tooltipLineIdentity(line.replace(/^(?:效果|被动)\s*[:：]\s*/, ""));
        if (seen.has(identity)) return false;
        seen.add(identity);
        // 只移除已被结构化属性完整覆盖的静态说明，保留触发条件和特殊效果。
        let remaining = line.normalize("NFKC").replace(/^(?:装备|效果|被动)\s*[:：]\s*/, "");
        remaining = remaining.replace(/\[\s*(?:力量|敏捷|智力)(?:\s*(?:or|或|\/|、)\s*(?:力量|敏捷|智力))+\s*\]/gi, "主属性");
        for (const [key, value] of stats) {
          const amount = String(number(value));
          const labels = [STAT_LABELS[key] || key, key, ...({crit: ["爆击", "Critical Strike", "Crit"], mastery: ["Mast"], versatility: ["Vers"]}[key] || [])];
          if (["strength", "agility", "intellect"].includes(key)) labels.push("主要属性", "主属性", "Primary");
          remaining = remaining.replace(/(?<=\d),(?=\d{3}(?:\D|$))/g, "");
          for (const label of labels) {
            const escapedAmount = amount.replace(/\./g, "\\.");
            const escapedLabel = label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
            remaining = remaining.replace(new RegExp(`(?:^|(?<=[\\s+、,/&和与及]))[+]?\\s*${escapedAmount}\\s*(?:点\\s*)?${escapedLabel}|${escapedLabel}\\s*[+]?\\s*${escapedAmount}(?![\\d.])`, "gi"), "");
          }
        }
        return Boolean(remaining.replace(/[\s+、,/&和与及。.!！]/g, ""));
      });
    return [...stats.map(([key, value]) => `${STAT_LABELS[key] || key} ${formatNumber(value)}`), ...descriptions]
      .join(" · ") || (variant?.effects_missing ? "特效数据待补全" : "无常驻属性说明");
  }

  function gemSortKey(item) {
    const variant = item.variants?.[0];
    const stats = variant?.stats || {};
    const secondary = SUMMARY_STATS.filter((key) => number(stats[key]) > 0)
      .sort((left, right) => number(stats[right]) - number(stats[left]) || statOrder(left) - statOrder(right));
    const primary = ["strength", "agility", "intellect"].some((key) => number(stats[key]) > 0)
      || number(variant?.metadata?.primary_stat_amount) > 0;
    const family = primary ? 0 : secondary.length ? SUMMARY_STATS.indexOf(secondary[0]) + 1 : 5;
    const pairing = secondary.length > 1 ? SUMMARY_STATS.indexOf(secondary[1]) + 1 : 0;
    const total = Object.values(stats).reduce((sum, value) => sum + number(value), 0);
    return [family, pairing, -total];
  }

  function sortedGems(rows) {
    return [...(rows || [])].sort((left, right) => {
      const leftKey = gemSortKey(left);
      const rightKey = gemSortKey(right);
      for (let index = 0; index < leftKey.length; index++) {
        if (leftKey[index] !== rightKey[index]) return leftKey[index] - rightKey[index];
      }
      return String(left.name).localeCompare(String(right.name), "zh-CN") || number(left.item_id) - number(right.item_id);
    });
  }

  function renderOptionGroup(element, rows, kind, emptyText) {
    element.innerHTML = rows?.length
      ? rows.map((item) => optionRow(item, kind)).join("")
      : `<div class="gear-option-empty">${escapeHtml(emptyText)}</div>`;
  }

  function renderSocketOptions() {
    const entry = selectedEntry();
    const rule = entry ? socketRule() : null;
    els.add_socket_option.hidden = !rule;
    els.add_socket.checked = Boolean(entry?.addedSocket && rule);
    els.add_socket.disabled = isSlotLocked();
    if (rule) {
      const itemName = bootstrap?.rules?.add_socket_item?.name || bootstrap?.rules?.add_socket_item?.itemName || "当前赛季插槽物品";
      els.add_socket_copy.textContent = isSlotLocked()
        ? "当前部位已锁定，请先解锁后再增加插槽。"
        : `${itemName} · 最多增加 ${Number(rule.max_additional || 1)} 个`;
    }
    const count = socketCapacity(entry);
    els.gem_section.hidden = count <= 0;
    els.socket_summary.textContent = count ? `${(entry.gems || []).length}/${count} 个插槽` : "当前装备无插槽";
  }

  async function loadEnhancements(retry = false) {
    window.clearTimeout(enhancementRetryTimer);
    if (!retry) enhancementRetryCount = 0;
    const requestId = ++enhancementRequestId;
    renderSocketOptions();
    const entry = selectedEntry();
    const variantId = entry?.variant?.id || "";
    els.embellishment_list.innerHTML = els.gem_list.innerHTML = els.enchant_list.innerHTML = '<div class="gear-option-empty">正在读取兼容选项…</div>';
    const identity = [state.className, state.specName, state.selectedSlot].join(":");
    const params = new URLSearchParams({class: state.className, spec: state.specName, slot: state.selectedSlot, snapshot: "1", text_format: "1"});
    const current = () => requestId === enhancementRequestId
      && identity === [state.className, state.specName, state.selectedSlot].join(":")
      && String(variantId) === String(selectedEntry()?.variant?.id || "");
    try {
      if (!readEnhancements) throw new Error("增强目录组件未加载，请刷新页面重试。");
      const payload = await readEnhancements(branchUrl(`${endpoints.enhancements}?${params}`));
      if (!current()) return;
      if (payload.snapshot.state === "building") {
        enhancementGroups = {embellishments: [], gems: [], enchants: []};
        const message = enhancementRetryCount < 20 ? "正在准备增强目录，请稍候…" : "数据仍在准备，请稍后重新打开增强目录。";
        for (const el of [els.embellishment_list, els.gem_list, els.enchant_list]) renderOptionGroup(el, [], "", message);
        if (enhancementRetryCount++ < 20) enhancementRetryTimer = window.setTimeout(() => {
          if (current() && state.mode === "enhancement") loadEnhancements(true);
        }, 3000);
        return;
      }
      enhancementGroups = window.WowGearCatalog.selectEnhancements(payload, variantId);
      if (refreshCachedEnhancementText(enhancementGroups)) {
        persist();
        renderAll();
      }
      enhancementGroups.gems = sortedGems(enhancementGroups.gems);
      renderOptionGroup(els.embellishment_list, enhancementGroups.embellishments, "embellishment", entry?.variant?.type === "crafted_equipment" ? "当前制造装备没有兼容美化。" : "美化只能应用到制造装备。" );
      renderOptionGroup(els.gem_list, enhancementGroups.gems, "gem", entry ? "当前装备没有可用插槽或宝石。" : "请先为该槽位选择装备。" );
      renderOptionGroup(els.enchant_list, enhancementGroups.enchants, "enchant", entry ? "当前槽位没有永久附魔。" : "请先为该槽位选择装备。" );
      renderSocketOptions();
      syncSlotLocks();
    } catch (error) {
      if (!current()) return;
      renderOptionGroup(els.embellishment_list, [], "embellishment", error.message);
      renderOptionGroup(els.gem_list, [], "gem", error.message);
      renderOptionGroup(els.enchant_list, [], "enchant", error.message);
    }
  }

  function findCandidate(itemId) {
    return candidates.find((item) => Number(item.item_id) === Number(itemId));
  }

  function refreshCachedItemText(entry, item, fresh) {
    if (!(fresh?.text_schema_version >= 2)) return false;
    const changed = entry.item?.text_schema_version !== 2 || entry.item?.description !== (item.description || "")
      || entry.variant.text_schema_version !== 2 || entry.variant.tooltip !== (fresh.tooltip || "")
      || JSON.stringify(entry.variant.effects || []) !== JSON.stringify(fresh.effects || []);
    if (!changed) return false;
    entry.item = {...entry.item, description: item.description || "", text_schema_version: 2};
    entry.variant = {...entry.variant, effects: fresh.effects || [], tooltip: fresh.tooltip || "", text_schema_version: 2};
    return true;
  }

  function refreshCachedEnhancementText(groups) {
    const rows = Object.values(groups).flat();
    let changed = false;
    Object.values(state.equipment).forEach((entry) => {
      if (!entry) return;
      for (const applied of [...(entry.gems || []), entry.enchant, entry.embellishment].filter(Boolean)) {
        const item = rows.find((row) => Number(row.item_id) === Number(applied.item?.item_id));
        const fresh = item?.variants?.find((row) => Number(row.id) === Number(applied.variant?.id));
        if (fresh && refreshCachedItemText(applied, item, fresh)) changed = true;
      }
      if (entry.resolvedEffects && entry.variant?.text_schema_version >= 2) {
        entry.resolvedEffects = [...(entry.variant.effects || []), ...(entry.embellishment?.variant?.effects || [])];
      }
    });
    return changed;
  }

  function refreshCachedEquipmentStats(rows) {
    let changed = false;
    Object.entries(state.equipment).forEach(([slot, entry]) => {
      if (!entry?.variant || entry.external) return;
      const item = rows.find((row) => Number(row.item_id) === Number(entry.item?.item_id));
      const fresh = item?.variants?.find((row) => Number(row.id) === Number(entry.variant.id)
        && Number(row.item_level) === Number(entry.variant.item_level));
      if (!fresh) return;
      if (Array.isArray(fresh.fabled_stats)
          && JSON.stringify(fresh.fabled_stats) !== JSON.stringify(entry.variant.fabled_stats)) {
        entry.variant = {...entry.variant, fabled_stats: fresh.fabled_stats};
        changed = true;
      }
      // 同一项链变体的中央孔数纠错须同步到旧配装，不改变制造绿字或锁定。
      if (slot === "neck" && Number.isInteger(fresh.socket_count)
          && (entry.variant.socket_count !== fresh.socket_count
              || JSON.stringify(entry.variant.socket_types) !== JSON.stringify(fresh.socket_types))) {
        entry.variant = {...entry.variant, socket_count: fresh.socket_count, socket_types: fresh.socket_types || []};
        entry.gems = (entry.gems || []).slice(0, fresh.socket_count);
        changed = true;
      }
      if (refreshCachedItemText(entry, item, fresh)) {
        if (entry.resolvedEffects) entry.resolvedEffects = [...(fresh.effects || []), ...(entry.embellishment?.variant?.effects || [])];
        changed = true;
      }
      // 只补齐同一物品、同一变体中缺失的基础属性，不更换装备或制造绿字。
      const keys = [primaryStatKey(), "stamina", "armor", "bonus_armor"];
      let entryChanged = false;
      for (const key of keys) {
        if (!number(fresh.stats?.[key])) continue;
        if (!number(entry.variant.stats?.[key])) {
          entry.variant.stats = {...entry.variant.stats, [key]: fresh.stats[key]};
          entryChanged = true;
        }
        if (entry.resolvedStats && !number(entry.resolvedStats[key])) {
          entry.resolvedStats = {...entry.resolvedStats, [key]: fresh.stats[key]};
          entryChanged = true;
        }
      }
      if (entryChanged) {
        if (fresh.tooltip) entry.variant.tooltip = fresh.tooltip;
        changed = true;
      }
    });
    return changed;
  }

  function lockedWeaponConflict(variant, targetSlot) {
    const furyTitanGrip = state.className === "Warrior" && state.specName === "Fury";
    if (targetSlot === "main_hand" && variant.metadata?.two_handed && !furyTitanGrip && state.equipment.off_hand && isSlotLocked("off_hand")) {
      return "副手已锁定，请先解锁副手后再装备双手武器。";
    }
    if (targetSlot === "off_hand" && state.equipment.main_hand?.variant?.metadata?.two_handed && !furyTitanGrip && isSlotLocked("main_hand")) {
      return "主手双手武器已锁定，请先解锁主手后再修改副手。";
    }
    return "";
  }

  function validateEquipment(variant, targetSlot) {
    const furyTitanGrip = state.className === "Warrior" && state.specName === "Fury";
    const lockedConflict = lockedWeaponConflict(variant, targetSlot);
    if (lockedConflict) return lockedConflict;
    if (targetSlot === "off_hand" && state.equipment.main_hand?.variant?.metadata?.two_handed && !furyTitanGrip) {
      return "主手已装备双手武器，不能同时装备副手。";
    }
    const group = variant.unique_group;
    const limit = Number(variant.max_equipped || 0);
    if (group && limit) {
      const conflicts = [];
      Object.entries(state.equipment).forEach(([slot, entry]) => {
        if (slot === targetSlot || !entry) return;
        if (entry.variant?.unique_group === group) conflicts.push(entry.item?.name || slotLabel(slot));
        if (entry.embellishment?.variant?.unique_group === group) conflicts.push(entry.embellishment.item?.name || slotLabel(slot));
      });
      if (conflicts.length >= limit) return `“${group}”最多只能装备 ${limit} 件；与 ${conflicts.join("、")} 冲突。`;
    }
    return "";
  }

  async function addItem(item, variant, targetSlot = state.selectedSlot) {
    if (blockLockedSlot(targetSlot)) return;
    if (targetSlot !== state.selectedSlot) {
      toast("栏位已切换，请在当前栏位重新选择装备。", true);
      return;
    }
    const error = validateEquipment(variant, targetSlot);
    if (error) { toast(error, true); return; }
    const current = state.equipment[targetSlot] || null;
    if (Number(current?.item?.item_id) === Number(item.item_id) && Number(current?.variant?.id) === Number(variant.id)) {
      renderDetail();
      openDetail();
      return;
    }
    const replacing = Boolean(current);
    const furyTitanGrip = state.className === "Warrior" && state.specName === "Fury";
    if (targetSlot === "main_hand" && variant.metadata?.two_handed && state.equipment.off_hand && !furyTitanGrip) {
      delete state.equipment.off_hand;
      toast("已装备双手武器，副手装备已移除。")
    }
    const entry = {
      item: compactItem(item),
      variant: structuredClone(variant),
      selectedStats: [],
      resolvedStats: null,
      resolvedEffects: null,
      embellishment: null,
      gems: [],
      enchant: null,
      addedSocket: false,
      external: false,
    };
    if (variant.type === "crafted_equipment") {
      const pool = variant.crafting_options?.stat_pool || ["crit", "haste", "mastery", "versatility"];
      const count = Number(variant.crafting_options?.stat_count || 2);
      entry.selectedStats = pool.slice(0, count);
    }
    state.equipment[targetSlot] = entry;
    if (entry.selectedStats.length) await resolveCraftedEntry(entry);
    persist();
    renderAll();
    if (state.mode === "enhancement") loadEnhancements();
    if (targetSlot === state.selectedSlot && state.mode !== "enhancement") openDetail();
    toast(`${item.name} 已${replacing ? "替换" : "装备"}到${slotLabel(targetSlot)}`);
  }

  function slotLabel(slot) {
    return bootstrap?.slots?.find((row) => row.key === slot)?.label || slot;
  }

  function compactEnhancement(item, variant) {
    return {item: compactItem(item), variant: structuredClone(variant)};
  }

  function validateEnhancement(kind, variant) {
    const entry = selectedEntry();
    if (!entry) return "请先选择装备。";
    if (kind === "embellishment" && entry.variant?.type !== "crafted_equipment") return "美化只能应用到制造装备。";
    if (kind === "gem" && !socketCapacity(entry)) return "请先为当前装备增加宝石插槽。";
    if (kind === "embellishment" && variant.unique_group && variant.max_equipped) {
      const replacingSame = entry.embellishment?.variant?.unique_group === variant.unique_group;
      const conflicts = [];
      Object.values(state.equipment).forEach((row) => {
        if (!row) return;
        if (row.variant?.is_intrinsic_embellishment && row.variant?.unique_group === variant.unique_group) conflicts.push(row.item?.name || "自带美化装备");
        if ((!replacingSame || row !== entry) && row.embellishment?.variant?.unique_group === variant.unique_group) conflicts.push(row.embellishment.item?.name || "已应用美化");
      });
      if (conflicts.length >= Number(variant.max_equipped)) return `该美化分组最多可使用 ${variant.max_equipped} 件；与 ${conflicts.join("、")} 冲突。`;
    }
    return "";
  }

  async function applyEnhancement(kind, item, variant) {
    if (blockLockedSlot()) return;
    const error = validateEnhancement(kind, variant);
    if (error) { toast(error, true); return; }
    const entry = selectedEntry();
    const value = compactEnhancement(item, variant);
    if (kind === "embellishment") {
      entry.embellishment = value;
      if (entry.selectedStats?.length) await resolveCraftedEntry(entry);
    } else if (kind === "gem") {
      const capacity = socketCapacity(entry);
      entry.gems = Array.isArray(entry.gems) ? entry.gems : [];
      if (entry.gems.length < capacity) entry.gems.push(value);
      else entry.gems[capacity - 1] = value;
    } else if (kind === "enchant") {
      entry.enchant = value;
    }
    persist();
    renderAll();
    if (state.mode === "enhancement") loadEnhancements();
    toast(`${item.name} 已应用到${slotLabel(state.selectedSlot)}`);
  }

  function gemCountLimit(variant, entry = selectedEntry()) {
    if (!entry) return 0;
    const currentCount = (entry.gems || []).filter((gem) => Number(gem.variant?.id) === Number(variant.id)).length;
    let limit = socketCapacity(entry) - (entry.gems || []).length + currentCount;
    if (variant.unique_group && Number(variant.max_equipped) > 0) {
      let equipped = 0;
      Object.values(state.equipment).forEach((row) => (row?.gems || []).forEach((gem) => {
        if (row === entry && Number(gem.variant?.id) === Number(variant.id)) return;
        if (gem.variant?.unique_group === variant.unique_group) equipped++;
      }));
      limit = Math.min(limit, Number(variant.max_equipped) - equipped);
    }
    return Math.max(0, limit);
  }

  function setGemCount(item, variant, count) {
    if (blockLockedSlot()) return;
    const error = validateEnhancement("gem", variant);
    if (error) { toast(error, true); return; }
    const entry = selectedEntry();
    const gems = entry.gems || [];
    const matches = (gem) => Number(gem.variant?.id) === Number(variant.id);
    const currentCount = gems.filter(matches).length;
    if (!Number.isInteger(count) || count < 0 || count > gemCountLimit(variant, entry)) {
      toast("宝石数量超过可用插槽或装备唯一上限，请先减少其他宝石。", true);
      loadEnhancements();
      return;
    }
    if (count === currentCount) return;
    let retained = 0;
    entry.gems = gems.filter((gem) => !matches(gem) || ++retained <= count);
    for (let index = currentCount; index < count; index++) entry.gems.push(compactEnhancement(item, variant));
    persist();
    renderAll();
    if (state.mode === "enhancement") loadEnhancements();
    toast(`${item.name} 已镶嵌 ${count} 颗`);
  }

  async function resolveCraftedEntry(entry) {
    if (!entry?.variant?.id || entry.variant.type !== "crafted_equipment") return;
    try {
      const payload = await requestJson(endpoints.crafted, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          variant_id: entry.variant.id,
          selected_stats: entry.selectedStats || [],
          embellishment_variant_id: entry.embellishment?.variant?.id || null,
          class_name: state.className,
          spec_name: state.specName,
        }),
      });
      entry.resolvedStats = payload.resolved_stats || null;
      entry.resolvedEffects = payload.effects || null;
    } catch (error) {
      toast(error.message, true);
    }
  }

  function renderDetail() {
    const entry = selectedEntry();
    if (!entry) {
      els.detail_content.innerHTML = '<div class="gear-detail-empty">从候选列表选择装备后，可在这里切换品级、制造绿字、查看属性与强化。</div>';
      return;
    }
    const item = entry.item;
    const variant = entry.variant;
    const candidate = findCandidate(item.item_id);
    const availableVariants = candidate?.variants || (isPtr ? [] : [variant]);
    // A saved default is not the first newly available rank. Show its actual
    // identity until the user explicitly chooses a replacement.
    const savedOption = isPtr && !availableVariants.some(row => row.id === variant.id)
      ? `<option selected disabled value="">已保存：${escapeHtml(variantLabel(variant))}</option>` : "";
    const stats = entry.resolvedStats || variant.stats || {};
    const source = sourceText(variant).replaceAll("\n", " · ");
    const crafting = variant.type === "crafted_equipment" ? craftingFields(entry) : "";
    const applied = appliedMarkup(entry);
    const effects = entry.resolvedEffects || variant.effects || [];
    const description = tooltipText(item, variant);
    els.detail_content.innerHTML = `
      <div class="gear-detail-identity"${tooltipAttrs(item, variant)}>${iconMarkup(item)}<div><h3 class="gear-detail-name">${escapeHtml(item.name)}</h3><div class="gear-detail-meta">装等 ${variant.item_level || entry.itemLevel || "-"}<br>${escapeHtml(source)}</div></div></div>
      <div class="gear-detail-fields">
        <label class="gear-detail-field"><span>${variant.type === "crafted_equipment" ? "品质/装等" : "品级/等级"}</span><select id="gear-detail-variant">${savedOption}${availableVariants.map((row) => `<option value="${row.id}"${row.id === variant.id ? " selected" : ""}>${escapeHtml(variantLabel(row))}</option>`).join("")}</select></label>
        ${crafting}
      </div>
      <div class="gear-detail-stats">${sortedStatEntries(stats).filter(([, value]) => number(value)).map(([key, value]) => `<div class="gear-detail-stat"><span>${escapeHtml(STAT_LABELS[key] || key)}</span><span>${formatNumber(value)}</span></div>`).join("") || '<span class="gear-no-effects">该变体没有可直接累加的静态属性。</span>'}
        ${(variant.fabled_stats || []).map((stat) => `<div class="gear-detail-stat gear-detail-stat--fabled"><span>${escapeHtml(stat.name_zh)}</span><span>+${formatNumber(stat.amount)}</span></div>`).join("")}</div>
      ${applied}
      ${description ? '<div class="gear-detail-effects"><h3>装备描述</h3><div class="gear-detail-description"></div></div>' : ""}
      <div class="gear-detail-effects"><h3>装备特效</h3>${effects.length ? effects.map((effect) => `<div class="gear-effect-line">${escapeHtml(effectText(effect))}</div>`).join("") : '<span class="gear-no-effects">无触发型特效</span>'}</div>
      <div class="gear-detail-actions"><button type="button" class="gear-btn" data-open-enhancements>配置强化</button><button type="button" class="gear-btn gear-btn--danger-quiet" data-remove-item>移除装备</button></div>`;
    if (description) {
      window.WowItemTooltip.renderContent(els.detail_content.querySelector('.gear-detail-description'), {
        name: item.name, description,
      });
    }
    syncSlotLocks();
  }

  function craftingFields(entry) {
    const pool = entry.variant.crafting_options?.stat_pool || ["crit", "haste", "mastery", "versatility"];
    const count = Number(entry.variant.crafting_options?.stat_count || 2);
    return Array.from({length: count}, (_unused, index) => `<label class="gear-detail-field"><span>制造绿字 ${index + 1}</span><select data-crafted-stat="${index}">${pool.map((key) => `<option value="${escapeHtml(key)}"${entry.selectedStats?.[index] === key ? " selected" : ""}>${escapeHtml(STAT_LABELS[key] || key)}</option>`).join("")}</select></label>`).join("");
  }

  function appliedMarkup(entry) {
    const rows = [];
    if (entry.embellishment) rows.push(["embellishment", `美化：${entry.embellishment.item.name}`]);
    (entry.gems || []).forEach((gem, index) => rows.push([`gem:${index}`, `宝石 ${index + 1}：${gem.item.name}`]));
    if (entry.enchant) rows.push(["enchant", `附魔：${entry.enchant.item.name}`]);
    if (!rows.length) return '<div class="gear-applied"><h3>已应用强化</h3><span class="gear-no-effects">尚未选择美化、宝石或附魔</span></div>';
    return `<div class="gear-applied"><h3>已应用强化</h3>${rows.map(([key, label]) => `<div class="gear-applied-chip"><span>${escapeHtml(label)}</span><button type="button" data-remove-enhancement="${escapeHtml(key)}">移除</button></div>`).join("")}</div>`;
  }

  function addStats(target, stats) {
    Object.entries(stats || {}).forEach(([key, value]) => {
      if (number(value)) target[key] = number(target[key]) + number(value);
    });
  }

  function totalsAndEffects() {
    const totals = {};
    const lockedTotals = {};
    const unlockedTotals = {};
    const effects = [];
    let equipped = 0;
    let missingStats = 0;
    equippedEntries().forEach(([slot, entry]) => {
      equipped += 1;
      const equipmentStats = entry.resolvedStats || entry.variant?.stats || {};
      if (!Object.values(equipmentStats).some((value) => number(value))) missingStats += 1;
      const slotTotals = {};
      addStats(slotTotals, equipmentStats);
      (entry.gems || []).forEach((gem) => addStats(slotTotals, gem.variant?.stats));
      addStats(slotTotals, entry.enchant?.variant?.stats);
      addStats(slotTotals, entry.embellishment?.variant?.stats);
      addStats(totals, slotTotals);
      addStats(isSlotLocked(slot) ? lockedTotals : unlockedTotals, slotTotals);
      const entryEffects = entry.resolvedEffects || entry.variant?.effects || [];
      entryEffects.forEach((effect) => effects.push({slot: entry.item?.name || "装备", text: effectText(effect)}));
      if (!entry.resolvedEffects) (entry.embellishment?.variant?.effects || []).forEach((effect) => effects.push({slot: entry.embellishment.item.name, text: effectText(effect)}));
      (entry.enchant?.variant?.effects || []).forEach((effect) => effects.push({slot: entry.enchant.item.name, text: effectText(effect)}));
      (entry.gems || []).forEach((gem) => (gem.variant?.effects || []).forEach((effect) => effects.push({slot: gem.item.name, text: effectText(effect)})));
    });
    return {totals, lockedTotals, unlockedTotals, effects: effects.filter((row) => row.text), equipped, missingStats};
  }

  function effectSummaryGroups() {
    const groups = [
      {key: "gems", label: "宝石", unit: "颗", empty: "未镶嵌宝石"},
      {key: "enchants", label: "附魔", unit: "处", empty: "未应用附魔"},
      {key: "equipment", label: "装备特效", unit: "件", empty: "暂无装备特效"},
      {key: "embellishments", label: "美化", unit: "件", empty: "未应用美化"},
    ].map((group) => ({...group, count: 0, stats: {}, rows: new Map()}));
    const fabled = {key: "fabled", label: "异闻装备", count: 0, stats: {}, rows: []};
    function collect(groupIndex, applied, slot, includeStats = true, requireEffect = false) {
      if (!applied) return;
      const variant = applied.variant || {};
      const descriptions = [...new Set((variant.effects || []).map(effectText).filter(Boolean))];
      if (requireEffect && !descriptions.length && !variant.effects_missing) return;
      const stats = includeStats ? variant.stats || {} : {};
      const name = applied.item?.name || "未命名装备";
      // 同名但品质、装等、属性或效果不同的对象不能合并。
      const key = JSON.stringify([applied.item?.item_id || name, variant.id || variant.key,
        variant.item_level, variant.crafting_quality, stats, descriptions]);
      const group = groups[groupIndex];
      if (!group.rows.has(key)) group.rows.set(key, {
        name, count: 0, stats: {}, descriptions, sources: new Map(), missing: variant.effects_missing,
      });
      const row = group.rows.get(key);
      row.count += 1;
      const label = slotLabel(slot);
      row.sources.set(label, (row.sources.get(label) || 0) + 1);
      group.count += 1;
      addStats(row.stats, stats);
      addStats(group.stats, stats);
    }
    equippedEntries().forEach(([slot, entry]) => {
      (entry.gems || []).forEach((gem) => collect(0, gem, slot));
      collect(1, entry.enchant, slot);
      // resolvedEffects 已混合装备与附加美化，分类使用各自的中央变体事实。
      const intrinsic = Boolean(entry.variant?.is_intrinsic_embellishment);
      collect(intrinsic ? 3 : 2, entry, slot, false, !intrinsic);
      collect(3, entry.embellishment, slot);
      if (isPtr && Array.isArray(entry.variant?.fabled_stats) && entry.variant.fabled_stats.length) {
        entry.variant.fabled_stats.forEach(({key, amount}) => {
          fabled.stats[key] = number(fabled.stats[key]) + number(amount);
        });
        fabled.count += 1;
        fabled.rows.push({name: entry.item?.name || "异闻装备", sources: [slotLabel(slot)], count: 1});
      }
    });
    const summaries = groups.map((group) => ({...group, rows: [...group.rows.values()].map((row) => ({
      ...row, sources: [...row.sources].map(([slot, count]) => `${slot}${count > 1 ? ` ×${count}` : ""}`),
    }))}));
    if (fabled.count) summaries.push(fabled);
    return summaries;
  }

  function effectSummaryMarkup(groups) {
    const statText = (stats) => sortedStatEntries(stats).filter(([, value]) => number(value))
      .map(([key, value]) => `${STAT_LABELS[key] || key} ${number(value) > 0 ? "+" : ""}${formatNumber(value)}`).join(" · ");
    return groups.map((group) => {
      const fabled = group.key === "fabled";
      const config = bootstrap?.fabled;
      const total = fabled ? Object.entries(config?.stat_labels || {}).filter(([key]) => number(group.stats[key]))
        .map(([key, label]) => `${label} +${formatNumber(group.stats[key])}`).join(" · ") : statText(group.stats);
      const count = fabled ? `${group.count}/${config?.max_equipped || 4} 件` : `${group.count} ${group.unit}`;
      return `<section class="gear-effect-group" data-effect-group="${group.key}">
        <header class="gear-effect-group-heading"><h4>${group.label}</h4><span>${count}</span></header>
        ${total ? `<p class="gear-effect-group-total"${fabled ? "" : ' title="已计入上方属性，不含触发增益"'}>${fabled ? "异闻属性合计" : "常驻属性合计"}：${escapeHtml(total)}</p>` : ""}
        ${group.rows.length ? `<ul class="gear-effect-group-items">${group.rows.map((row) =>
          `<li class="gear-effect-entry" title="${escapeHtml(row.sources.join("、"))}"><div class="gear-effect-entry-heading"><strong>${escapeHtml(row.name)}</strong>${row.count > 1 ? `<span class="gear-effect-count">×${row.count}</span>` : ""}</div></li>`
        ).join("")}</ul>` : `<p class="gear-no-effects">${group.empty}</p>`}
      </section>`;
    }).join("");
  }

  function secondaryPercentage(key, value) {
    if (!SECONDARY_STATS.has(key)) return null;
    const conversion = bootstrap?.rules?.secondary_stat_conversion?.[`${state.className}:${state.specName}`] || {};
    const perPercent = number(conversion[`${key}_per_percent`]);
    if (!perPercent) return null;
    const coefficient = key === "mastery" ? number(conversion.mastery_coefficient) || 1 : 1;
    const basePercent = number(BASE_SECONDARY_PERCENTAGES[key]);
    const ratingPercent = number(value) / perPercent;
    return (basePercent + ratingPercent) * coefficient;
  }

  function secondaryPercentageTitle(key) {
    if (key === "crit") return "含 5% 基础暴击";
    if (key === "mastery") return "含 8% 基础精通，并应用当前专精精通系数";
    return "无增益状态下按固定比例换算";
  }

  function renderStats() {
    const {totals, lockedTotals, unlockedTotals, effects, equipped, missingStats} = totalsAndEffects();
    const keys = [primaryStatKey(), ...SUMMARY_STATS];
    const max = Math.max(1, ...keys.map((key) => number(totals[key])));
    els.stat_grid.innerHTML = keys.map((key) => {
      const value = number(totals[key]);
      const percent = secondaryPercentage(key, value);
      const percentageMarkup = percent === null
        ? ""
        : `<small class="gear-stat-percent" title="${escapeHtml(secondaryPercentageTitle(key))}">${formatNumber(percent)}%</small>`;
      return `<div class="gear-stat-card" data-stat="${escapeHtml(key)}"><span class="gear-stat-label">${escapeHtml(STAT_LABELS[key] || "属性")}</span><div class="gear-stat-equation"><span class="gear-stat-term"><strong>${formatNumber(lockedTotals[key])}</strong><small>锁定</small></span><span class="gear-stat-operator">+</span><span class="gear-stat-term"><strong>${formatNumber(unlockedTotals[key])}</strong><small>未锁定</small></span><span class="gear-stat-operator">=</span><span class="gear-stat-term gear-stat-current"><strong>${formatNumber(value)}</strong><small>当前</small></span>${percentageMarkup}</div><span class="gear-stat-bar" style="--stat-progress:${Math.max(value ? 8 : 0, value / max * 100)}%;--stat-color:${STAT_COLORS[key] || "#64748b"}"></span></div>`;
    }).join("");
    els.effect_list.innerHTML = effectSummaryMarkup(effectSummaryGroups());
    els.stats_context.textContent = missingStats
      ? `已装备 ${equipped}/${equipmentSlots().length} · ${missingStats} 件缺少静态属性数据；百分比仍包含 5% 基础暴击与 8% 基础精通`
      : `已装备 ${equipped}/${equipmentSlots().length} · 含 5% 基础暴击；8% 基础精通与装备精通一并乘以当前专精系数`;
    const unsupported = unsupportedEquipmentSlots();
    if (unsupported.length) els.stats_context.textContent += `；另保留未支持槽位 ${unsupported.join("、")}，不计入属性与 SimC 导出`;
  }

  function previewSlotMarkup(slotKey) {
    const slot = bootstrap?.slots?.find((row) => row.key === slotKey) || {key: slotKey, label: slotKey};
    const entry = state.equipment[slotKey];
    const item = entry?.item;
    const variant = entry?.variant;
    const enhancements = enhancementLines(entry);
    const source = item ? sourceText(variant).replaceAll("\n", "；") : "";
    const shortSource = item ? shortSourceText(variant) : "";
    const tooltip = item ? tooltipAttrs(item, variant) : "";
    return `<button type="button" class="gear-preview-slot${item ? "" : " is-empty"}" data-preview-slot="${escapeHtml(slotKey)}"${tooltip}>
      ${item ? iconMarkup(item, "gear-preview-slot-icon") : '<span class="gear-preview-slot-icon gear-preview-slot-placeholder" aria-hidden="true">◇</span>'}
      <span class="gear-preview-slot-copy">
        <span class="gear-preview-slot-label">${escapeHtml(slot.label)}</span>
        <strong>${escapeHtml(item?.name || "未装备")}</strong>
        ${source ? `<small class="gear-preview-slot-source" title="${escapeHtml(source)}"><span class="gear-preview-source-label">来源</span><span class="gear-preview-source-value">${escapeHtml(shortSource)}</span></small>` : ""}
        ${enhancements.length ? `<span class="gear-preview-slot-enhancements">${enhancements.map((line) => `<small>${escapeHtml(line)}</small>`).join("")}</span>` : ""}
      </span>
      <span class="gear-preview-slot-level">${variant?.item_level || entry?.itemLevel || "—"}</span>
    </button>`;
  }

  function renderPreview() {
    if (!els.preview) return;
    const currentClass = classPayload() || {};
    const currentSpec = specPayload() || {};
    const {totals, effects, equipped} = totalsAndEffects();
    const levels = equippedEntries()
      .map(([, entry]) => number(entry?.variant?.item_level || entry?.itemLevel))
      .filter((value) => value > 0);
    const averageLevel = levels.length ? Math.round(levels.reduce((sum, value) => sum + value, 0) / levels.length) : 0;
    const completion = equipmentSlots().length ? Math.min(100, equipped / equipmentSlots().length * 100) : 0;
    const catalog = bootstrap?.catalog || {};
    const keys = equipmentSlots().map((slot) => slot.key);
    els.preview_left.innerHTML = keys.filter((key) => PREVIEW_LEFT_SLOTS.includes(key)).map(previewSlotMarkup).join("");
    els.preview_right.innerHTML = keys.filter((key) => !PREVIEW_LEFT_SLOTS.includes(key)).map(previewSlotMarkup).join("");
    els.preview_class.textContent = currentClass.name || state.className;
    els.preview_spec.textContent = currentSpec.name || state.specName;
    els.preview_spec_fallback.textContent = String(currentSpec.name || state.specName || "专").slice(0, 1);
    const specIconUrl = publishedImageUrl(currentSpec.icon);
    if (!specIconUrl) els.preview_spec_icon.removeAttribute("src");
    else if (els.preview_spec_icon.getAttribute("src") !== specIconUrl) els.preview_spec_icon.src = specIconUrl;
    const specIconLoaded = Boolean(specIconUrl && els.preview_spec_icon.complete && els.preview_spec_icon.naturalWidth);
    els.preview_spec_icon.alt = specIconUrl ? `${currentSpec.name || state.specName}专精图标` : "";
    els.preview_spec_icon.hidden = !specIconLoaded;
    els.preview_spec_fallback.hidden = specIconLoaded;
    els.preview_item_level.textContent = String(averageLevel || 0);
    els.preview_count.textContent = `${equipped} / ${equipmentSlots().length}`;
    els.preview_season.textContent = `${catalog.season?.name || "当前赛季"} · ${catalog.game_build || "正式服"}`;
    els.preview_progress_bar.style.width = `${completion}%`;
    els.preview_progress_copy.textContent = equipped ? `已完成 ${equipped} 个装备槽位` : "尚未选择装备";
    const statKeys = [primaryStatKey(), ...SUMMARY_STATS];
    els.preview_stats.innerHTML = statKeys.map((key) => {
      const value = number(totals[key]);
      const percent = secondaryPercentage(key, value);
      return `<div class="gear-preview-stat"><span>${escapeHtml(STAT_LABELS[key] || key)}</span><strong>${formatNumber(value)}</strong>${percent === null ? "" : `<small title="${escapeHtml(secondaryPercentageTitle(key))}">${formatNumber(percent)}%</small>`}</div>`;
    }).join("");
    els.preview_effects.innerHTML = effectSummaryMarkup(effectSummaryGroups());
  }

  function renderView() {
    const preview = state.viewMode === "preview";
    page.querySelectorAll("[data-gear-editor]").forEach((node) => { node.hidden = preview; });
    els.preview.hidden = !preview;
    selectTab(els.view_editor, !preview);
    selectTab(els.view_preview, preview);
  }

  function renderMobileView() {
    page.dataset.mobileView = state.mobileView;
    page.querySelectorAll("button[data-mobile-view]").forEach((button) => selectTab(button, button.dataset.mobileView === state.mobileView));
  }

  function renderAll() {
    renderSlots();
    renderMode();
    renderDetail();
    renderStats();
    renderPreview();
    renderView();
    renderMobileView();
    renderCandidates();
  }

  function openDetail() {
    els.detail_panel.classList.add("is-open");
  }

  function closeDetail() {
    els.detail_panel.classList.remove("is-open");
  }

  async function switchVariant(variantId) {
    if (blockLockedSlot()) { renderDetail(); return; }
    const entry = selectedEntry();
    const item = findCandidate(entry?.item?.item_id);
    const variant = item?.variants?.find((row) => Number(row.id) === Number(variantId));
    if (!entry || !variant) return;
    const error = validateEquipment(variant, state.selectedSlot);
    if (error) { toast(error, true); renderDetail(); return; }
    entry.variant = structuredClone(variant);
    entry.resolvedStats = null;
    entry.resolvedEffects = null;
    entry.gems = (entry.gems || []).slice(0, socketCapacity(entry));
    if (variant.type === "crafted_equipment") {
      const pool = variant.crafting_options?.stat_pool || ["crit", "haste", "mastery", "versatility"];
      entry.selectedStats = (entry.selectedStats || []).filter((key) => pool.includes(key)).slice(0, Number(variant.crafting_options?.stat_count || 2));
      while (entry.selectedStats.length < Number(variant.crafting_options?.stat_count || 2)) {
        entry.selectedStats.push(pool.find((key) => !entry.selectedStats.includes(key)) || pool[0]);
      }
      await resolveCraftedEntry(entry);
    } else {
      entry.selectedStats = [];
      entry.embellishment = null;
    }
    persist();
    renderAll();
    if (state.mode === "enhancement") loadEnhancements();
  }

  async function changeCraftedStat(index, value) {
    if (blockLockedSlot()) { renderDetail(); return; }
    const entry = selectedEntry();
    if (!entry) return;
    const selected = [...(entry.selectedStats || [])];
    selected[index] = value;
    if (new Set(selected).size !== selected.length) {
      toast("制造装备的两项绿字不能相同。", true);
      renderDetail();
      return;
    }
    entry.selectedStats = selected;
    await resolveCraftedEntry(entry);
    persist();
    renderAll();
  }

  function removeEnhancement(key) {
    if (blockLockedSlot()) return;
    const entry = selectedEntry();
    if (!entry) return;
    if (key === "embellishment") entry.embellishment = null;
    else if (key === "enchant") entry.enchant = null;
    else if (key.startsWith("gem:")) entry.gems.splice(Number(key.split(":")[1]), 1);
    if (entry.variant?.type === "crafted_equipment" && entry.selectedStats?.length) resolveCraftedEntry(entry).then(() => { persist(); renderAll(); });
    else { persist(); renderAll(); }
  }

  function bytesToBase64Url(bytes) {
    let binary = "";
    for (const byte of bytes) binary += String.fromCharCode(byte);
    return btoa(binary).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
  }

  function base64UrlToBytes(value) {
    const normalized = value.replaceAll("-", "+").replaceAll("_", "/");
    const binary = atob(normalized + "=".repeat((4 - normalized.length % 4) % 4));
    return Uint8Array.from(binary, (character) => character.charCodeAt(0));
  }

  function shareEntryNeedsSnapshot(entry) {
    if (!entry?.variant?.id || !entry?.variant?.key || entry.external) return true;
    const enhancements = [entry.embellishment, ...(entry.gems || []), entry.enchant].filter(Boolean);
    return enhancements.some((row) => !row?.variant?.id || !row?.variant?.key || !row?.item?.item_id || row.external);
  }

  function compactVariantReference(row) {
    if (!row?.item?.item_id || !row?.variant?.key) return 0;
    return [
      Number(row.item.item_id),
      String(row.variant.key),
    ];
  }

  function compactShareState(currentState) {
    requireRestoredState();
    currentState = normalizeState(currentState);
    const equipment = Object.entries(currentState.equipment || {}).filter(([, entry]) => entry !== null).map(([slot, entry]) => {
      const mixedBatch = equipmentComponents(entry).some((component) => component.variant?.batch_key
        && component.variant.batch_key !== currentState.batchKey);
      if (mixedBatch || currentState.snapshotSlots.includes(slot) || !equipmentSlots().some((row) => row.key === slot) || shareEntryNeedsSnapshot(entry)) {
        if (isPtr) throw new Error("请先从当前 PTR 目录重新选择无法核对的装备。");
        return [slot, 0, 0, [], 0, [], 0, entry?.addedSocket ? 1 : 0, structuredClone(entry)];
      }
      return [
        slot,
        Number(entry.item?.item_id || 0),
        String(entry.variant?.key || ""),
        Array.isArray(entry.selectedStats) ? entry.selectedStats : [],
        compactVariantReference(entry.embellishment),
        (entry.gems || []).map(compactVariantReference).filter(Boolean),
        compactVariantReference(entry.enchant),
        entry.addedSocket ? 1 : 0,
      ];
    });
    return {
      v: SHARE_FORMAT_VERSION,
      c: currentState.className,
      s: currentState.specName,
      b: currentState.batchKey || bootstrap?.catalog?.batch_key || "",
      u: [currentState.selectedSlot, currentState.mode, currentState.viewMode, currentState.mobileView],
      e: equipment,
      l: currentState.lockedSlots || [],
    };
  }

  function assertCompleteResolution(rows, response, version) {
    if (response.warnings?.length) throw new Error(`配装未完整恢复，已保留原配装：${response.warnings.join("；")}`);
    const equipment = normalizeEquipment(response.equipment);
    const matches = (entry, reference) => {
      if (!reference) return !entry;
      if (!entry?.item || !entry?.variant) return false;
      // v2 knows only database IDs. The strict backend validates those IDs and
      // may refresh them to a newer batch; an ID change is not a lost choice.
      if (version === 2) return true;
      if (version === 3) {
        return Array.isArray(reference) && (reference[1] && reference[2]
          ? Number(entry.item.item_id) === Number(reference[1]) && entry.variant.key === reference[2]
          : Number(entry.variant.id) === Number(reference[0]));
      }
      return Array.isArray(reference) && Number(entry.item.item_id) === Number(reference[0]) && entry.variant.key === reference[1];
    };
    for (const row of rows) {
      if (row[8]) continue; // Complete raw snapshots are independently preserved below.
      const entry = equipment[canonicalSlot(row[0])];
      const validItem = entry?.item && Number(entry.item.item_id) === Number(row[1]);
      const validVariant = version === 4 ? entry?.variant?.key === row[2] : matches(entry, row[2]);
      const validEnhancements = row.length < 8 || (
        matches(entry?.embellishment, row[4]) && matches(entry?.enchant, row[6])
        && (entry?.gems || []).length === (row[5] || []).length
        && (row[5] || []).every((reference, index) => matches(entry?.gems?.[index], reference))
        && sameStoredValue(entry?.selectedStats || [], row[3] || [])
        && Boolean(entry?.addedSocket) === Boolean(row[7]));
      if (!validItem || !validVariant || !validEnhancements) {
        throw new Error(`${row[0]} 的装备或增强未完整恢复，已保留原配装。`);
      }
    }
  }

  async function hydrateSharePayload(payload) {
    if (!bootstrap?.slots?.length) throw new Error("装备槽位元数据尚未就绪，请稍后重试。");
    if (!Array.isArray(payload?.e)) {
      if (!payload || Object.hasOwn(payload, "v") || payload.version !== 1
        || !payload.equipment || typeof payload.equipment !== "object" || Array.isArray(payload.equipment)) {
        throw new Error("分享链接配装格式无效，已保留原配装。");
      }
      const next = normalizeState(payload);
      // Historical full states are snapshots, not proof of valid equipment.
      // Reuse strict raw-row validation without sending equipment a second time.
      const validated = await hydrateSharePayload({
        v: 4, c: payload.className, s: payload.specName, b: payload.batchKey,
        u: [next.selectedSlot, next.mode, next.viewMode, next.mobileView], l: next.lockedSlots,
        e: Object.entries(next.equipment).filter(([, entry]) => entry !== null)
          .map(([slot, entry]) => [slot, 0, 0, [], 0, [], 0, entry?.addedSocket ? 1 : 0, entry]),
      });
      return normalizeState({...next, snapshotSlots: validated.snapshotSlots,
        equipment: {...next.equipment, ...validated.equipment}});
    }
    const version = Number(payload.v);
    if (![2, 3, 4].includes(version)) throw new Error("分享链接版本无法识别，已保留原配装。");
    const ui = Array.isArray(payload.u) ? payload.u : [];
    const next = {
      className: payload.c,
      specName: payload.s,
      batchKey: payload.b,
      selectedSlot: ui[0],
      mode: ui[1],
      viewMode: ui[2],
      mobileView: ui[3],
      lockedSlots: payload.l,
      snapshotSlots: [],
      equipment: {},
    };
    const originalKeys = new Set();
    for (const row of payload.e) {
      if (!Array.isArray(row) || row.length < 3 || typeof row[0] !== "string" || !row[0]) {
        throw new Error("分享链接中的装备引用格式无效");
      }
      if (originalKeys.has(row[0])) throw new Error("分享链接包含重复装备槽位");
      originalKeys.add(row[0]);
    }
    // Compare every field except the slot spelling, including gems and raw data.
    const bySlot = normalizeEquipment(Object.fromEntries(payload.e.map((row) => [row[0], row.slice(1)])));
    const rows = Object.entries(bySlot).map(([slot, fields]) => [slot, ...fields]);
    const snapshots = Object.create(null);
    for (const row of rows) {
      if (row.length > 8 && row[8] !== null) {
        if (!row[8]?.item?.item_id || !row[8]?.variant || typeof row[8].variant !== "object") {
          throw new Error(`${row[0]} 的原始装备快照格式无效，已保留原配装。`);
        }
        snapshots[row[0]] = structuredClone(row[8]);
        next.snapshotSlots.push(row[0]);
      }
    }
    const requestRows = rows.filter((row) => !snapshots[row[0]] || equipmentSlots().some((slot) => slot.key === row[0]));
    const response = await requestJson(endpoints.share, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      // Keep the real v2/v3/v4 layout and raw fallback; backend owns resolution.
      body: JSON.stringify({...payload, strict: true, current: true, e: requestRows}),
    });
    assertCompleteResolution(requestRows, response, version);
    next.equipment = {...normalizeEquipment(response.equipment), ...snapshots};
    return normalizeState(next);
  }

  async function encodeShare(payload) {
    const bytes = new TextEncoder().encode(JSON.stringify(payload));
    if ("CompressionStream" in window) {
      const stream = new Blob([bytes]).stream().pipeThrough(new CompressionStream("gzip"));
      return `z${bytesToBase64Url(new Uint8Array(await new Response(stream).arrayBuffer()))}`;
    }
    return `j${bytesToBase64Url(bytes)}`;
  }

  async function decodeShare(code) {
    const prefix = code[0];
    const bytes = base64UrlToBytes(code.slice(1));
    if (prefix === "z") {
      if (!("DecompressionStream" in window)) throw new Error("当前浏览器不支持解压该分享链接。")
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
      return JSON.parse(new TextDecoder().decode(await new Response(stream).arrayBuffer()));
    }
    if (prefix !== "j") throw new Error("分享链接版本无法识别。")
    return JSON.parse(new TextDecoder().decode(bytes));
  }

  async function readSavedLoadouts() {
    try {
      const rows = JSON.parse(localStorage.getItem(LOADOUT_LIBRARY_KEY) || "[]");
      if (!Array.isArray(rows)) return [];
      return await Promise.all(rows.filter((row) => row && typeof row === "object" && typeof row.code === "string" && ["z", "j"].includes(row.code[0]))
        .slice(0, MAX_SAVED_LOADOUTS)
        .map(async (row) => ({
          id: String(row.id || ""),
          name: String(row.name || "未命名配装").slice(0, 40),
          className: String(row.className || ""),
          specName: String(row.specName || ""),
          equippedCount: await savedLoadoutEquippedCount(row),
          createdAt: String(row.createdAt || row.updatedAt || ""),
          updatedAt: String(row.updatedAt || row.createdAt || ""),
          code: row.code,
        })));
    } catch (_error) {
      return [];
    }
  }

  async function savedLoadoutEquippedCount(record) {
    try {
      const payload = await decodeShare(record.code);
      if (!Array.isArray(payload?.e)) return equippedEntries(normalizeState(payload)).length;
      const equipment = Object.fromEntries(payload.e.filter(Array.isArray).map((row) => [row[0],
        row[8] || (row[1] ? {item: {item_id: row[1]}} : null)]));
      return equippedEntries({equipment}).length;
    } catch (_error) {
      // An unreadable share is not evidence for its historical cached count.
      return null;
    }
  }

  function writeSavedLoadouts() {
    if (signal?.aborted) return;
    try {
      localStorage.setItem(LOADOUT_LIBRARY_KEY, JSON.stringify(savedLoadouts));
    } catch (_error) {
      throw new Error("浏览器本地存储空间不足，无法继续保存配装。");
    }
  }

  function loadoutIdentity(record) {
    const classRow = bootstrap?.classes?.find((row) => row.key === record.className);
    const specRow = classRow?.specs?.find((row) => row.key === record.specName);
    return `${classRow?.name || record.className} · ${specRow?.name || record.specName}`;
  }

  function loadoutTime(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "时间未知";
    return date.toLocaleString("zh-CN", {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"});
  }

  function renderSavedLoadouts() {
    const records = [
      ...savedLoadouts.map((record) => ({...record, loadoutSource: "local", sortTime: record.updatedAt})),
      ...onlineLoadouts.map((record) => ({...record, loadoutSource: "online", sortTime: record.updated_at})),
    ].sort((left, right) => new Date(right.sortTime || 0) - new Date(left.sortTime || 0));
    els.loadout_count.textContent = String(records.length);
    els.loadout_summary.textContent = records.length
      ? `本地 ${savedLoadouts.length} · 线上 ${onlineLoadouts.length}`
      : "本地与线上均无配装";
    els.loadout_list.innerHTML = records.length
      ? records.map((record) => {
          const online = record.loadoutSource === "online";
          const className = online ? record.class_name : record.className;
          const specName = online ? record.spec_name : record.specName;
          const updatedAt = online ? record.updated_at : record.updatedAt;
          const equipmentCopy = online ? "" : ` · ${record.equippedCount ?? "?"}/${equipmentSlots().length}`;
          const actions = online
            ? '<button type="button" data-load-online-loadout>载入</button><button type="button" data-overwrite-online-loadout>覆盖</button><button type="button" data-delete-online-loadout>删除</button>'
            : '<button type="button" data-load-local-loadout>载入</button><button type="button" data-overwrite-local-loadout>覆盖</button><button type="button" data-delete-local-loadout>删除</button>';
          return `<article class="gear-loadout-row" data-loadout-source="${record.loadoutSource}" data-loadout-id="${escapeHtml(record.id)}">
            <div class="gear-loadout-info"><strong title="${escapeHtml(record.name)}">${escapeHtml(record.name)} <em class="gear-loadout-source gear-loadout-source--${record.loadoutSource}">${online ? "线上" : "本地"}</em></strong><span>${escapeHtml(loadoutIdentity({className, specName}))}${equipmentCopy} · ${escapeHtml(loadoutTime(updatedAt))}</span></div>
            <div class="gear-loadout-actions">${actions}</div>
          </article>`;
        }).join("")
      : '<div class="gear-loadout-empty"><strong>还没有保存的配装</strong><br>输入名称后保存当前装备与强化选择。</div>';
  }

  function defaultLoadoutName() {
    const currentSpec = specPayload()?.name || state.specName || "当前专精";
    return `${currentSpec}配装 ${new Date().toLocaleDateString("zh-CN", {month: "2-digit", day: "2-digit"})}`;
  }

  function setLoadoutPanel(open, focusName = false) {
    if (open) setActionPanel(false);
    els.loadout_panel.hidden = !open;
    els.loadout_toggle.setAttribute("aria-expanded", String(open));
    if (!open) return;
    renderSavedLoadouts();
    if (els.online_list) {
      refreshOnlineLoadouts().catch((error) => toast(error.message || "线上配装读取失败。", true));
    }
    if (focusName) {
      if (!els.loadout_name.value.trim()) els.loadout_name.value = defaultLoadoutName();
      requestAnimationFrame(() => { els.loadout_name.focus(); els.loadout_name.select(); });
    }
  }

  function setActionPanel(open) {
    if (open) setLoadoutPanel(false);
    els.actions_panel.hidden = !open;
    els.actions_toggle.setAttribute("aria-expanded", String(open));
  }

  function loadoutRecordId() {
    return globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  }

  async function saveCurrentLoadout(name, existingId = "") {
    requireRestoredState();
    const normalizedName = String(name || "").trim().slice(0, 40);
    if (!normalizedName) throw new Error("请输入配装方案名称。");
    const count = equippedCount();
    if (!count) throw new Error("请至少选择一件装备后再保存。");
    let index = existingId ? savedLoadouts.findIndex((row) => row.id === existingId) : -1;
    if (index < 0) {
      index = savedLoadouts.findIndex((row) => row.className === state.className && row.specName === state.specName && row.name.toLocaleLowerCase() === normalizedName.toLocaleLowerCase());
    }
    if (index < 0 && savedLoadouts.length >= MAX_SAVED_LOADOUTS) {
      throw new Error(`本地最多保存 ${MAX_SAVED_LOADOUTS} 个配装方案，请先删除不需要的方案。`);
    }
    const now = new Date().toISOString();
    const previous = index >= 0 ? savedLoadouts[index] : null;
    const record = {
      id: previous?.id || loadoutRecordId(),
      name: normalizedName,
      className: state.className,
      specName: state.specName,
      equippedCount: count,
      createdAt: previous?.createdAt || now,
      updatedAt: now,
      code: await encodeShare(compactShareState(state)),
    };
    if (index >= 0) savedLoadouts.splice(index, 1);
    savedLoadouts.unshift(record);
    writeSavedLoadouts();
    renderSavedLoadouts();
    return {record, overwritten: Boolean(previous)};
  }

  async function loadSavedLoadout(record) {
    if (!confirmLoadoutReplacement(record)) return;
    replaceLoadout(await hydrateSharePayload(await decodeShare(record.code)));
    syncSelectors();
    persist();
    renderCatalogStatus();
    renderAll();
    await loadActiveBrowser();
    setLoadoutPanel(false);
    toast(`已载入“${record.name}”。`);
  }

  function deleteSavedLoadout(record) {
    if (!window.confirm(`删除本地配装“${record.name}”？`)) return;
    savedLoadouts = savedLoadouts.filter((row) => row.id !== record.id);
    writeSavedLoadouts();
    renderSavedLoadouts();
    toast(`已删除“${record.name}”。`);
  }

  function renderOnlineLoadouts() {
    if (!els.online_list) return;
    els.online_list.innerHTML = onlineLoadouts.length
      ? onlineLoadouts.map((record) => `<article class="gear-loadout-row" data-online-loadout-id="${Number(record.id)}">
          <div class="gear-loadout-info"><strong title="${escapeHtml(record.name)}">${escapeHtml(record.name)}</strong><span>${escapeHtml(loadoutIdentity({className: record.class_name, specName: record.spec_name}))} · ${escapeHtml(loadoutTime(record.updated_at))}</span></div>
          <div class="gear-loadout-actions"><button type="button" data-load-online>载入</button><button type="button" data-overwrite-online>覆盖</button><button type="button" data-delete-online>删除</button></div>
        </article>`).join("")
      : '<div class="gear-loadout-empty"><strong>还没有线上配装</strong><br>输入名称后保存，之后可在其他浏览器登录并载入。</div>';
  }

  async function refreshOnlineLoadouts() {
    if (!endpoints.onlineLoadouts || !els.online_list) return;
    els.online_list.innerHTML = '<div class="gear-loadout-empty">正在读取线上配装…</div>';
    const payload = await requestJson(endpoints.onlineLoadouts);
    onlineLoadouts = Array.isArray(payload.loadouts) ? payload.loadouts : [];
    renderOnlineLoadouts();
    renderSavedLoadouts();
  }

  async function openOnlineLoadouts() {
    if (!els.online_dialog) return;
    if (!els.online_name.value.trim()) els.online_name.value = defaultLoadoutName();
    els.online_message.textContent = "";
    els.online_dialog.showModal();
    try {
      await refreshOnlineLoadouts();
    } catch (error) {
      els.online_message.textContent = error.message;
    }
  }

  async function saveOnlineLoadout(existingRecord = null) {
    requireRestoredState();
    const name = existingRecord?.name || els.online_name?.value.trim() || "";
    if (!name) throw new Error("请输入线上配装名称。");
    if (!equippedCount()) throw new Error("请至少选择一件装备后再保存。");
    els.online_submit.disabled = true;
    try {
      const code = await encodeShare(compactShareState(state));
      const payload = await requestJson(endpoints.onlineLoadouts, {
        method: "POST",
        headers: {"Content-Type": "application/json", ...csrfHeaders()},
        body: JSON.stringify({id: existingRecord?.id || undefined, name, code}),
      });
      if (!existingRecord) els.online_name.value = "";
      els.online_message.textContent = "";
      await refreshOnlineLoadouts();
      toast(existingRecord
        ? `已用当前配装覆盖线上配装“${payload.loadout.name}”。`
        : `已保存线上配装“${payload.loadout.name}”。`);
    } finally {
      els.online_submit.disabled = false;
    }
  }

  async function loadOnlineLoadout(record) {
    if (!confirmLoadoutReplacement(record)) return;
    const payload = await requestJson(`${endpoints.onlineLoadouts}${Number(record.id)}/`);
    replaceLoadout(await hydrateSharePayload(await decodeShare(payload.loadout.code)));
    syncSelectors();
    persist();
    renderCatalogStatus();
    renderAll();
    await loadActiveBrowser();
    if (els.online_dialog?.open) els.online_dialog.close();
    setLoadoutPanel(false);
    toast(`已载入线上配装“${record.name}”。`);
  }

  async function deleteOnlineLoadout(record) {
    if (!window.confirm(`删除线上配装“${record.name}”？`)) return;
    await requestJson(`${endpoints.onlineLoadouts}${Number(record.id)}/`, {
      method: "DELETE",
      headers: csrfHeaders(),
    });
    onlineLoadouts = onlineLoadouts.filter((row) => Number(row.id) !== Number(record.id));
    renderOnlineLoadouts();
    renderSavedLoadouts();
    toast(`已删除线上配装“${record.name}”。`);
  }

  async function copyShare() {
    const code = await encodeShare(compactShareState(state));
    const url = new URL(page.dataset.pageUrl || location.pathname, location.origin);
    url.search = "";
    if (isPtr) url.searchParams.set("branch", "ptr");
    url.searchParams.set("code", code);
    if (url.toString().length > Number(bootstrap?.rules?.max_share_length || 8000)) {
      toast("分享链接仍然过长，请减少目录外装备后重试。", true);
      return;
    }
    signal?.throwIfAborted();
    await navigator.clipboard.writeText(url.toString());
    toast(`紧凑分享链接已复制（${url.toString().length} 字符）。`)
  }

  async function copyShortShare() {
    if (!equippedCount()) throw new Error("请至少选择一件装备后再创建短链接。");
    const code = await encodeShare(compactShareState(state));
    const payload = await requestJson(endpoints.shortLinks, {
      method: "POST",
      headers: {"Content-Type": "application/json", ...csrfHeaders()},
      body: JSON.stringify({code}),
    });
    const url = new URL(isPtr ? page.dataset.pageUrl : `/g/${payload.token}/`, location.origin);
    if (isPtr) {
      url.searchParams.set("branch", "ptr");
      url.searchParams.set("share", payload.token);
    }
    signal?.throwIfAborted();
    await navigator.clipboard.writeText(url.toString());
    toast(`分享短链接已复制（${url.toString().length} 字符）。`);
  }

  function simcToken(value, fallback) {
    const token = String(value || "")
      .normalize("NFKD")
      .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
      .toLowerCase()
      .replace(/[’']/g, "")
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "");
    return token || fallback;
  }

  function simcActorToken(value) {
    return String(value || "warrior").toLowerCase().replace(/[^a-z]/g, "") || "warrior";
  }

  function simcVariantBonusIds(entry) {
    return [...(entry?.variant?.bonus_ids || []), ...(entry?.embellishment?.variant?.bonus_ids || [])]
      .map((value) => Number(value))
      .filter((value) => value > 0);
  }

  function simcEquipmentLine(slot, entry) {
    const itemId = Number(entry?.item?.item_id || 0);
    if (!itemId) return "";
    const itemToken = simcToken(entry.item?.simc_token || entry.item?.name_en, `item_${itemId}`);
    const fields = [`id=${itemId}`];
    const itemLevel = Number(entry.variant?.item_level || entry.itemLevel || 0);
    if (itemLevel > 0) fields.push(`ilevel=${itemLevel}`);
    const bonusIds = simcVariantBonusIds(entry);
    if (bonusIds.length) fields.push(`bonus_id=${bonusIds.join("/")}`);
    const craftedStats = (entry.selectedStats || []).map((key) => SIMC_CRAFTED_STAT_IDS[key]).filter(Boolean);
    if (craftedStats.length) fields.push(`crafted_stats=${craftedStats.join("/")}`);
    const quality = Number(entry.variant?.crafting_quality || 0);
    if (quality > 0) fields.push(`crafting_quality=${quality}`);
    const gemIds = (entry.gems || []).map((row) => Number(row?.item?.item_id || 0)).filter(Boolean);
    if (gemIds.length) fields.push(`gem_id=${gemIds.join("/")}`);
    const enchantId = Number(
      entry.enchant?.item?.enchantment_id
      || entry.enchant?.variant?.metadata?.enchantment_id
      || entry.enchant?.item?.item_id
      || 0
    );
    if (enchantId > 0) fields.push(`enchant_id=${enchantId}`);
    return `${slot}=${itemToken},${fields.join(",")}`;
  }

  function buildSimcProfile() {
    const actor = simcActorToken(state.className);
    const spec = simcToken(state.specName, "fury");
    const lines = [
      "# WowDaily 职业配装器导出",
      `${actor}="WowDaily Gear Builder"`,
      "level=90",
      `spec=${spec}`,
      "",
    ];
    (bootstrap?.slots || []).forEach((slot) => {
      const entry = state.equipment[slot.key];
      const equipmentLine = simcEquipmentLine(slot.simc_key || slot.key, entry);
      if (!equipmentLine) return;
      const itemLevel = Number(entry.variant?.item_level || entry.itemLevel || 0);
      lines.push(`# ${entry.item?.name || `物品 #${entry.item?.item_id}`}${itemLevel ? ` (${itemLevel})` : ""}`);
      lines.push(equipmentLine);
    });
    return lines.join("\n").trim();
  }

  async function copySimcProfile() {
    requireRestoredState();
    if (!equippedCount()) {
      toast("请至少选择一件装备后再复制 SimC。", true);
      return;
    }
    const profile = buildSimcProfile();
    signal?.throwIfAborted();
    await navigator.clipboard.writeText(profile);
    toast(`已复制 ${equippedCount()} 件装备的 SimC Profile。`);
    const unsupported = unsupportedEquipmentSlots();
    if (unsupported.length) toast(`未支持槽位 ${unsupported.join("、")} 已保留在配装中，但未包含在 SimC 导出中。`, true);
  }

  async function restoreShareIfPresent() {
    const params = new URLSearchParams(location.search);
    const shortToken = String(page.dataset.initialShareToken || params.get("share") || "").trim();
    let code = params.get("code");
    if (shortToken) {
      const url = endpoints.shortLinkDetail.replace("__TOKEN__", encodeURIComponent(shortToken));
      code = (await requestJson(url)).code;
    }
    if ((shortToken || params.has("code")) && !code) throw new Error("分享链接配装格式无效，未载入空配装。");
    if (!code) return false;
    try {
      state = await hydrateSharePayload(await decodeShare(code));
      toast("已从分享链接恢复配装。")
      return true;
    } catch (error) {
      toast(error.message || "分享链接解析失败。", true);
      throw error;
    }
  }

  async function importSimc() {
    // Use the same authoritative slot metadata as export, including commented bag rows.
    const profile = els.simc_input.value.trim().replace(/^([ \t]*(?:#[ \t]*)?)(\w+)([ \t]*=)/gm, (line, prefix, key, assignment) => {
      const slot = equipmentSlots().find((row) => row.key === canonicalSlot(key));
      return slot ? `${prefix}${slot.simc_key || slot.key}${assignment}` : line;
    });
    if (!profile) { els.simc_message.textContent = "请先粘贴 SimC Profile。"; return; }
    if (!window.confirm("导入 SimC 将整套替换当前配装（包括锁定部位），并解除所有部位锁定。未保存的修改将丢失，已保存方案不受影响；身上和背包装备仍会按原规则加入备选装备。是否继续？")) return;
    els.simc_submit.disabled = true;
    els.simc_message.textContent = "正在解析…";
    try {
      const payload = await requestJson(endpoints.simc, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({profile}),
      });
      // Prepare the replacement without mutating the draft if parsing or inventory saving fails.
      const next = normalizeState({...state, equipment: {}, lockedSlots: [], snapshotSlots: [],
        batchKey: payload.catalog?.batch_key || bootstrap?.catalog?.batch_key || ""});
      if (payload.identity?.class_name && payload.identity?.spec_name) {
        next.className = payload.identity.class_name;
        next.specName = payload.identity.spec_name;
      }
      let importedCount = 0;
      (payload.equipment || []).forEach((row) => {
        if (!row.slot) return;
        const slot = canonicalSlot(row.slot);
        const item = row.item || {item_id: row.item_id, name: row.name || `物品 #${row.item_id}`};
        next.equipment[slot] = {
          item: compactItem(item),
          variant: row.variant || {id: null, item_level: row.item_level, stats: {}, effects: [], type: "external", bonus_ids: row.bonus_ids || [], crafting_quality: row.crafting_quality || 0},
          itemLevel: row.item_level || 0,
          selectedStats: row.crafted_stats || [],
          resolvedStats: null,
          resolvedEffects: null,
          embellishment: null,
          gems: (row.gems || []).map((gem) => gem.item && gem.variant ? compactEnhancement(gem.item, gem.variant) : {item: {item_id: gem.item_id, name: gem.name}, variant: gem.variant || {stats: {}, effects: []}, external: true}),
          enchant: row.enchant ? (row.enchant.item && row.enchant.variant ? compactEnhancement(row.enchant.item, row.enchant.variant) : {item: {item_id: row.enchant.item_id, name: row.enchant.name}, variant: row.enchant.variant || {stats: {}, effects: []}, external: true}) : null,
          addedSocket: Boolean((row.gems || []).length > Number(row.variant?.socket_count || 0) && socketRule(slot)),
          external: Boolean(row.external),
          rawValue: row.raw_value || "",
        };
        importedCount++;
      });
      if (endpoints.ownedItems && Array.isArray(payload.owned_equipment) && payload.owned_equipment.length) {
        const items = payload.owned_equipment.filter((row) => row.item_id && row.slot).map((row) => ({
          variant_id: row.variant_id, item_id: row.item_id, slot: canonicalSlot(row.slot), item_level: row.item_level,
          bonus_ids: row.bonus_ids || [], selected_stats: row.crafted_stats || [], source: row.import_source || "simc_bag",
          name: row.name, enhancements: {gems: row.gems || [], enchant: row.enchant || null},
          snapshot: {name: row.name, stats: row.variant?.stats || {}, sources: row.variant?.sources || []},
        }));
        await requestJson(endpoints.ownedItems, {
          method: "POST", headers: {"Content-Type": "application/json", ...csrfHeaders()}, body: JSON.stringify({items}),
        });
      }
      replaceLoadout(next);
      syncSelectors();
      persist();
      renderAll();
      await loadCandidates(true);
      els.simc_dialog.close();
      els.simc_message.textContent = "";
      toast(`已导入 ${importedCount} 个装备槽位${endpoints.ownedItems ? `，并记录 ${payload.owned_equipment?.length || 0} 件备选装备` : ""}。`);
      (payload.warnings || []).slice(0, 3).forEach((warning) => toast(warning, true));
    } catch (error) {
      els.simc_message.textContent = error.message;
    } finally {
      els.simc_submit.disabled = false;
    }
  }

  function bindEvents() {
    if (els.save_online) els.save_online.addEventListener("click", () => openOnlineLoadouts());
    if (els.copy_short_share) els.copy_short_share.addEventListener("click", () => copyShortShare().catch((error) => toast(error.message, true)));
    if (els.online_submit) els.online_submit.addEventListener("click", () => saveOnlineLoadout().catch((error) => { els.online_message.textContent = error.message; }));
    if (els.online_list) els.online_list.addEventListener("click", (event) => {
      const row = event.target.closest("[data-online-loadout-id]");
      const record = onlineLoadouts.find((item) => Number(item.id) === Number(row?.dataset.onlineLoadoutId));
      if (!record) return;
      if (event.target.closest("[data-load-online]")) loadOnlineLoadout(record).catch((error) => { els.online_message.textContent = error.message; });
      if (event.target.closest("[data-overwrite-online]")) saveOnlineLoadout(record).catch((error) => { els.online_message.textContent = error.message; });
      if (event.target.closest("[data-delete-online]")) deleteOnlineLoadout(record).catch((error) => { els.online_message.textContent = error.message; });
    });
    els.save_loadout.addEventListener("click", () => setLoadoutPanel(true, true));
    els.loadout_toggle.addEventListener("click", () => setLoadoutPanel(els.loadout_panel.hidden));
    els.actions_toggle.addEventListener("click", () => setActionPanel(els.actions_panel.hidden));
    els.actions_panel.addEventListener("click", (event) => {
      event.stopPropagation();
      if (event.target.closest(".gear-action-item")) setActionPanel(false);
    });
    els.loadout_close.addEventListener("click", () => setLoadoutPanel(false));
    els.loadout_save_form.addEventListener("submit", async (event) => {
      event.preventDefault();
      els.loadout_submit.disabled = true;
      try {
        const result = await saveCurrentLoadout(els.loadout_name.value);
        els.loadout_name.value = "";
        toast(result.overwritten ? `已覆盖“${result.record.name}”。` : `已保存“${result.record.name}”。`);
      } catch (error) {
        toast(error.message, true);
      } finally {
        els.loadout_submit.disabled = false;
      }
    });
    els.loadout_list.addEventListener("click", async (event) => {
      const row = event.target.closest("[data-loadout-id]");
      const source = row?.dataset.loadoutSource;
      const record = source === "online"
        ? onlineLoadouts.find((item) => Number(item.id) === Number(row?.dataset.loadoutId))
        : savedLoadouts.find((item) => item.id === row?.dataset.loadoutId);
      if (!record) return;
      if (source === "online") {
        try {
          if (event.target.closest("[data-delete-online-loadout]")) await deleteOnlineLoadout(record);
          if (event.target.closest("[data-overwrite-online-loadout]")) await saveOnlineLoadout(record);
          if (event.target.closest("[data-load-online-loadout]")) await loadOnlineLoadout(record);
        } catch (error) {
          toast(error.message || "线上配装操作失败。", true);
        }
        return;
      }
      if (event.target.closest("[data-delete-local-loadout]")) {
        deleteSavedLoadout(record);
        return;
      }
      if (event.target.closest("[data-overwrite-local-loadout]")) {
        try {
          const result = await saveCurrentLoadout(record.name, record.id);
          toast(`已用当前配装覆盖“${result.record.name}”。`);
        } catch (error) {
          toast(error.message, true);
        }
        return;
      }
      if (event.target.closest("[data-load-local-loadout]")) {
        try {
          await loadSavedLoadout(record);
        } catch (error) {
          toast(error.message || "本地配装解析失败。", true);
        }
      }
    });
    document.addEventListener("click", (event) => {
      if (!els.loadout_panel.hidden && !els.loadout_manager.contains(event.target)) setLoadoutPanel(false);
      if (!els.actions_panel.hidden && !els.action_manager.contains(event.target)) setActionPanel(false);
    }, {signal});
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !els.loadout_panel.hidden) setLoadoutPanel(false);
      if (event.key === "Escape" && !els.actions_panel.hidden) setActionPanel(false);
    }, {signal});
    els.preview_spec_icon.addEventListener("load", () => {
      els.preview_spec_icon.hidden = false;
      els.preview_spec_fallback.hidden = true;
    });
    els.preview_spec_icon.addEventListener("error", () => {
      els.preview_spec_icon.hidden = true;
      els.preview_spec_fallback.hidden = false;
    });
    els.view_editor.addEventListener("click", () => {
      state.viewMode = "editor";
      persist();
      renderView();
    });
    els.view_preview.addEventListener("click", () => {
      state.viewMode = "preview";
      persist();
      renderPreview();
      renderView();
    });
    els.preview.addEventListener("click", async (event) => {
      const slot = event.target.closest("[data-preview-slot]")?.dataset.previewSlot;
      if (!slot) return;
      state.selectedSlot = slot;
      state.viewMode = "editor";
      state.mobileView = "browser";
      persist();
      renderAll();
      await loadActiveBrowser();
    });
    els.class_select.addEventListener("change", async () => {
      const className = els.class_select.value;
      const selectedClass = bootstrap.classes.find((row) => row.key === className);
      const specName = selectedClass?.specs?.[0]?.key || "";
      const viewMode = state.viewMode;
      state = loadStored(className, specName);
      state.className = className;
      state.specName = specName;
      state.viewMode = viewMode;
      syncSelectors(); persist(); renderAll();
      await Promise.all([refreshCurrentState(), loadActiveBrowser()]);
    });
    els.spec_select.addEventListener("change", async () => {
      const viewMode = state.viewMode;
      state = loadStored(state.className, els.spec_select.value);
      state.className = els.class_select.value;
      state.specName = els.spec_select.value;
      state.viewMode = viewMode;
      persist(); renderAll();
      await Promise.all([refreshCurrentState(), loadActiveBrowser()]);
    });
    els.slot_list.addEventListener("click", async (event) => {
      const lock = event.target.closest("[data-toggle-slot-lock]");
      if (lock) { toggleSlotLock(lock.dataset.toggleSlotLock); return; }
      const button = event.target.closest("[data-slot]");
      if (!button) return;
      state.selectedSlot = button.dataset.slot;
      state.mobileView = "browser";
      persist(); renderAll();
      await loadActiveBrowser();
    });
    els.mode_equipment.addEventListener("click", async () => { state.mode = "equipment"; persist(); renderMode(); await loadCandidates(true); });
    els.mode_enhancement.addEventListener("click", async () => { state.mode = "enhancement"; persist(); renderMode(); await loadEnhancements(); });
    if (els.mode_owned) els.mode_owned.addEventListener("click", async () => { state.mode = "owned"; persist(); renderMode(); await loadOwnedItems(); });
    els.source_filter.addEventListener("change", () => loadCandidates(true));
    els.quick_filters.addEventListener("change", (event) => {
      if (event.target.matches("[data-exclude-source], [data-exclude-stat]")) loadCandidates(true);
    });
    els.search_input.addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = window.setTimeout(() => loadCandidates(true), 250); });
    els.load_more.addEventListener("click", () => loadCandidates(false));
    els.candidate_list.addEventListener("click", (event) => {
      const ownButton = event.target.closest("[data-add-owned]");
      if (ownButton) {
        event.stopPropagation();
        const item = findCandidate(ownButton.dataset.addOwned);
        const variant = item?.variants?.find((candidate) => Number(candidate.id) === Number(ownButton.dataset.ownedVariantId));
        if (item && variant) saveCandidateAsOwned(item, variant, ownButton).catch((error) => {
          ownButton.disabled = false;
          ownButton.classList.remove("is-saving");
          ownButton.setAttribute("aria-label", `将${item.name}加入备选`);
          toast(error.message, true);
        });
        return;
      }
      const row = event.target.closest(".gear-candidate-row[data-select-item]");
      if (!row) return;
      const item = findCandidate(row.dataset.selectItem);
      const variant = item?.variants?.find((candidate) => Number(candidate.id) === Number(row.dataset.variantId));
      if (item && variant) addItem(item, variant, row.dataset.candidateSlot);
    });
    if (els.owned_list) els.owned_list.addEventListener("click", async (event) => {
      const remove = event.target.closest("[data-remove-owned]");
      if (remove) {
        event.stopPropagation();
        try {
          await requestJson(`${endpoints.ownedItems}${remove.dataset.removeOwned}/`, {method: "DELETE", headers: csrfHeaders()});
          await loadOwnedItems(); toast("已从备选装备中移除。");
        } catch (error) { toast(error.message, true); }
        return;
      }
      const row = event.target.closest("[data-equip-owned]");
      const owned = ownedItems.find((item) => Number(item.id) === Number(row?.dataset.equipOwned));
      if (owned?.item && owned?.variant) await addItem(owned.item, owned.variant);
      else if (owned) toast("目录外装备仅保留记录，无法自动切换变体。", true);
    });
    if (els.owned_list) els.owned_list.addEventListener("keydown", (event) => {
      if (!["Enter", " "].includes(event.key) || event.target.closest("button")) return;
      const row = event.target.closest("[data-equip-owned]");
      if (!row) return;
      event.preventDefault(); row.click();
    });
    els.candidate_list.addEventListener("keydown", (event) => {
      if (!['Enter', ' '].includes(event.key) || event.target.closest("button")) return;
      const row = event.target.closest(".gear-candidate-row[data-select-item]");
      if (!row) return;
      event.preventDefault();
      row.click();
    });
    els.enhancement_browser.addEventListener("change", (event) => {
      const control = event.target.closest("[data-add-enhancement]");
      if (!control) return;
      if (blockLockedSlot()) { loadEnhancements(); return; }
      const groupKey = control.dataset.addEnhancement;
      const root = control.closest(".gear-option-list");
      const sourceRows = root === els.embellishment_list ? enhancementGroups.embellishments : root === els.gem_list ? enhancementGroups.gems : enhancementGroups.enchants;
      const item = sourceRows?.find((row) => Number(row.item_id) === Number(control.dataset.itemId));
      const variant = item?.variants?.find((row) => Number(row.id) === Number(control.dataset.variantId));
      if (control.hasAttribute("data-gem-count")) {
        if (item && variant) setGemCount(item, variant, Number(control.value));
        return;
      }
      if (groupKey === "gem" && socketCapacity() === 2) {
        if (item && variant) setGemCount(item, variant, control.checked ? 1 : 0);
        return;
      }
      if (!control.checked) {
        if (groupKey === "gem") {
          const index = (selectedEntry()?.gems || []).findIndex((row) => Number(row.variant?.id) === Number(control.dataset.variantId));
          if (index >= 0) removeEnhancement(`gem:${index}`);
        } else {
          removeEnhancement(groupKey);
        }
        if (state.mode === "enhancement") loadEnhancements();
        return;
      }
      if (item && variant) applyEnhancement(groupKey, item, variant);
    });
    els.add_socket.addEventListener("change", () => {
      if (blockLockedSlot()) { els.add_socket.checked = Boolean(selectedEntry()?.addedSocket); return; }
      const entry = selectedEntry();
      if (!entry || !socketRule()) return;
      entry.addedSocket = els.add_socket.checked;
      entry.gems = (entry.gems || []).slice(0, socketCapacity(entry));
      persist();
      renderAll();
      loadEnhancements();
    });
    els.detail_content.addEventListener("change", (event) => {
      if (event.target.id === "gear-detail-variant") switchVariant(event.target.value);
      if (event.target.matches("[data-crafted-stat]")) changeCraftedStat(Number(event.target.dataset.craftedStat), event.target.value);
    });
    els.detail_content.addEventListener("click", (event) => {
      if (event.target.closest("[data-remove-item]")) {
        if (blockLockedSlot()) return;
        delete state.equipment[state.selectedSlot]; persist(); renderAll(); loadCandidates(true);
      }
      const remove = event.target.closest("[data-remove-enhancement]");
      if (remove) removeEnhancement(remove.dataset.removeEnhancement);
      if (event.target.closest("[data-open-enhancements]")) { state.mode = "enhancement"; persist(); renderMode(); loadEnhancements(); closeDetail(); }
    });
    page.querySelectorAll("button[data-mobile-view]").forEach((button) => button.addEventListener("click", () => { state.mobileView = button.dataset.mobileView; persist(); renderMobileView(); }));
    els.detail_close.addEventListener("click", closeDetail);
    els.import_simc.addEventListener("click", () => els.simc_dialog.showModal());
    if (els.open_assistant) els.open_assistant.addEventListener("click", () => {
      sessionStorage.setItem("wowdaily:gear-assistant:draft:v1", JSON.stringify(state));
      window.location.href = endpoints.assistant;
    });
    els.copy_simc.addEventListener("click", () => copySimcProfile().catch((error) => toast(error.message || "复制 SimC 失败。", true)));
    els.simc_submit.addEventListener("click", importSimc);
    els.copy_share.addEventListener("click", () => copyShare().catch((error) => toast(error.message, true)));
    els.clear.addEventListener("click", () => {
      if (!window.confirm("清空当前职业专精的全部配装（包括锁定部位），并解除所有部位锁定？已保存方案和备选装备不受影响。")) return;
      state.equipment = {};
      state.lockedSlots = [];
      state.snapshotSlots = [];
      persist(); renderAll(); loadCandidates(true);
      toast("当前配装已全部清空。");
    });
  }

  async function initialize() {
    try {
      const payload = await requestJson(endpoints.bootstrap);
      signal?.throwIfAborted();
      bootstrap = payload;
      const restored = !session.shareImported && await restoreShareIfPresent();
      signal?.throwIfAborted();
      if (!restored) {
        const desired = session.selection || {};
        const classes = bootstrap.classes || [];
        const cls = classes.find(row => row.key === (desired.className || state.className)) || classes[0];
        const spec = cls?.specs?.find(row => row.key === (desired.specName || state.specName)) || cls?.specs?.[0];
        const className = cls?.key || state.className, specName = spec?.key || state.specName;
        state = {...loadStored(className, specName), className, specName};
      }
      if (!state.batchKey) state.batchKey = bootstrap.catalog?.batch_key || "";
      syncSelectors();
      if (!isPtr || bootstrap.catalog?.available) {
        persist();
        if (restored) session.markShareImported?.();
      }
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) return;
        void refreshCurrentState();
      }, {signal});
      renderCatalogStatus();
      renderAll();
      // 先显示本地装备；方案库恢复完成后再开放保存操作，避免覆盖旧方案。
      savedLoadouts = await readSavedLoadouts();
      signal?.throwIfAborted();
      renderSavedLoadouts();
      bindEvents();
      page.setAttribute("aria-busy", "false");
      if (els.online_list) refreshOnlineLoadouts().catch((error) => toast(error.message || "线上配装读取失败。", true));
      await Promise.all([refreshCurrentState(), loadActiveBrowser()]);
    } catch (error) {
      if (signal?.aborted) return;
      restorationError = error.message || "配装恢复失败";
      els.catalog_status.textContent = "配装器初始化失败";
      els.catalog_status.classList.add("is-error");
      els.candidate_list.innerHTML = `<div class="gear-empty-state"><div><strong>页面初始化失败</strong>${escapeHtml(error.message)}</div></div>`;
      toast(error.message, true);
    } finally {
      page.setAttribute("aria-busy", "false");
    }
  }

  signal?.addEventListener("abort", () => {
    ++candidateRequestId; ++enhancementRequestId; ++refreshSequence;
    clearTimeout(candidateRetryTimer); clearTimeout(enhancementRetryTimer); clearTimeout(searchTimer);
  });
  initialize();
})();
