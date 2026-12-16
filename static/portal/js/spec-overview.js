(() => {
  "use strict";

  const root = document.getElementById("spec-overview");
  if (!root) return;

  const cards = root.querySelectorAll("[data-spec-module]");
  const moduleRequests = new WeakMap();
  const numberFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 });
  const dateFormat = new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  });

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined && text !== null) element.textContent = String(text);
    return element;
  }

  function asArray(value) { return Array.isArray(value) ? value : []; }
  function firstArray(payload, keys) {
    for (const key of keys) {
      const direct = payload?.[key];
      const nested = payload?.data?.[key];
      if (Array.isArray(direct)) return direct;
      if (Array.isArray(nested)) return nested;
    }
    return [];
  }
  function value(row, keys, fallback = "—") {
    for (const key of keys) {
      const resolved = String(key).split(".").reduce((current, part) => current?.[part], row);
      if (resolved !== undefined && resolved !== null && resolved !== "") return resolved;
    }
    return fallback;
  }
  function metric(raw, suffix = "") {
    const numeric = Number(raw);
    return Number.isFinite(numeric) ? `${numberFormat.format(numeric)}${suffix}` : String(raw ?? "—");
  }

  function rankingList(rows, describe, { ranked = true } = {}) {
    const list = node(ranked ? "ol" : "ul", "spec-module-list");
    rows.slice(0, 20).forEach((row, index) => {
      const description = describe(row, index);
      const item = node("li", `spec-module-row${ranked ? "" : " spec-module-row--fact"}${description.className ? ` ${description.className}` : ""}`);
      const copy = node(description.detail_url ? "a" : "span", "spec-module-copy");
      if (description.detail_url) copy.href = description.detail_url;
      const title = node("span", "spec-module-title");
      title.append(node("strong", "", description.title));
      const badges = asArray(description.badges).filter(badge => badge?.confidence === "高" && typeof badge.label === "string" && badge.label);
      if (badges.length) {
        const group = node("span", "spec-player-badges");
        group.setAttribute("aria-label", "高置信度角色标签");
        badges.forEach(badge => {
          const chip = node("span", "spec-player-badge", badge.label);
          chip.title = `高置信度 · ${badge.scope || "仅限近期公开样本"} · 查看角色详情了解依据`;
          group.append(chip);
        });
        title.append(group);
      }
      copy.append(title, node("small", "", description.detail));
      if (description.audit) {
        const audit = node("details", "spec-module-audit");
        audit.append(node("summary", "", "查看冻结配置"), node("small", "", description.audit));
        copy.append(audit);
      }
      if (ranked) item.append(node("span", "spec-module-rank", `#${value(row, ["rank"], index + 1)}`));
      item.append(copy, node("span", "spec-module-metric", description.metric));
      list.append(item);
    });
    return list;
  }

  function positiveNumber(raw) {
    const numeric = Number(raw);
    return Number.isFinite(numeric) && numeric > 0 ? numeric : null;
  }

  function sampleDetail(row, extras = []) {
    const count = positiveNumber(value(row, ["sample_size", "count"], null));
    return [...extras.filter(Boolean), count ? `样本 n=${numberFormat.format(count)}` : "样本未提供", count && count < 20 ? "样本有限" : ""].filter(Boolean).join(" · ");
  }

  function overviewDetailUrl(kind, id, difficulty = null) {
    const className = root.dataset.className;
    const specName = root.dataset.specName;
    if (!className || !specName || !id) return "";
    const params = new URLSearchParams({ [kind === "dungeons" ? "dungeon_id" : "boss_id"]: id });
    if (kind === "raid" && difficulty !== null) params.set("difficulty", difficulty);
    return `/portal/spec/${encodeURIComponent(className)}/${encodeURIComponent(specName)}/${kind}/?${params}`;
  }

  function renderPlayers(payload) {
    const players = firstArray(payload, ["players", "items"]);
    if (!players.length) return null;
    return rankingList(players, (player) => ({
      title: value(player, ["character_name", "name"]),
      detail: [
        [value(player, ["realm"], ""), String(value(player, ["region"], "")).toUpperCase()].filter(Boolean).join(" · "),
        positiveNumber(player.item_level) ? `装等 ${metric(player.item_level)}` : "",
        value(player, ["guild_name"], ""),
      ].filter(Boolean).join(" · "),
      metric: `${metric(value(player, ["score", "rating"]))} M+ 评分`,
      detail_url: value(player, ["detail_url"], ""),
      badges: player.observation_badges,
    }));
  }

  function renderMythicPlus(payload) {
    const dungeons = firstArray(payload, ["dungeons", "items"]);
    if (!dungeons.length) return null;
    return rankingList(dungeons, (dungeon) => ({
      title: value(dungeon, ["dungeon_name", "name", "short_name"]),
      detail: sampleDetail(dungeon, [
        positiveNumber(dungeon?.keystone?.avg) ? `平均 +${metric(dungeon.keystone.avg)}` : "",
        value(dungeon?.clear_time, ["median_fmt"], ""),
      ]),
      metric: `${payload.metric_unit === "HPS" ? "中位 HPS" : "中位 DPS"} ${metric(value(dungeon?.dps, ["median", "avg"], "—"))}`,
      detail_url: overviewDetailUrl("dungeons", dungeon.dungeon_id),
    }), { ranked: false });
  }

  function renderRaid(payload, difficulty = null) {
    const difficulties = asArray(payload?.difficulties);
    if (difficulties.length) {
      const entries = difficulties.map((difficulty) => ({
        label: value(difficulty, ["label"], "团本表现"),
        block: renderRaid({ metric_unit: payload.metric_unit, zone_groups: difficulty?.zone_groups }, difficulty?.difficulty),
      }));
      const container = node("div", "spec-module-raid-tabs");
      const tabList = node("div", "spec-module-raid-tablist");
      tabList.setAttribute("role", "tablist");
      tabList.setAttribute("aria-label", "团本难度");
      const panels = node("div", "spec-module-raid-panels");
      const tabs = [];
      const panelsByIndex = [];
      const activateTab = (activeIndex) => {
        tabs.forEach((tab, index) => {
          const active = index === activeIndex;
          tab.setAttribute("aria-selected", String(active));
          tab.tabIndex = active ? 0 : -1;
          tab.classList.toggle("is-active", active);
          panelsByIndex[index].hidden = !active;
        });
      };
      entries.forEach((entry, index) => {
        const tabId = `raid-tab-${index}`;
        const panelId = `raid-panel-${index}`;
        const button = node("button", "spec-module-raid-tab", entry.label);
        button.type = "button";
        button.id = tabId;
        button.setAttribute("role", "tab");
        button.setAttribute("aria-controls", panelId);
        button.addEventListener("click", () => activateTab(index));
        const panel = node("div", "spec-module-raid-panel");
        panel.id = panelId;
        panel.setAttribute("role", "tabpanel");
        panel.setAttribute("aria-labelledby", tabId);
        panel.append(entry.block || node("p", "spec-module-raid-empty", "暂无数据"));
        tabs.push(button);
        panelsByIndex.push(panel);
        tabList.append(button);
        panels.append(panel);
      });
      container.append(tabList, panels);
      activateTab(0);
      return container;
    }
    const zones = firstArray(payload, ["zone_groups"]);
    const bosses = firstArray(payload, ["bosses", "items"]);
    if (!zones.length && !bosses.length) return null;
    const container = node("div", "spec-module-zone-list");
    const groups = zones.length ? zones : [{ bosses }];
    groups.forEach((zone) => {
      const zoneBosses = asArray(zone?.bosses);
      if (!zoneBosses.length) return;
      const group = node("section", "spec-module-zone");
      const zoneName = value(zone, ["instance_name", "zone_cn", "zone_name", "name"], "首领数据");
      group.append(node("h3", "spec-module-zone-title", zoneName));
      group.append(rankingList(zoneBosses, (boss) => ({
        title: value(boss, ["boss_name", "name"]),
        detail: sampleDetail(boss, [value(boss?.kill_time, ["median_fmt"], "")]),
        metric: `${payload.metric_unit === "HPS" ? "中位 HPS" : "中位 DPS"} ${metric(value(boss?.dps, ["median", "avg"], "—"))}`,
        detail_url: overviewDetailUrl("raid", boss.boss_id, difficulty),
      }), { ranked: false }));
      container.append(group);
    });
    return container.childElementCount ? container : null;
  }

  const renderers = {
    "players": renderPlayers,
    "mythic-plus": renderMythicPlus,
    "raid": renderRaid,
  };

  function updatedAt(payload) {
    const raw = payload?.updated_at || payload?.data?.updated_at || payload?.result_updated_at;
    if (!raw) return "未提供";
    const parsed = new Date(raw);
    return Number.isNaN(parsed.getTime()) ? String(raw) : dateFormat.format(parsed);
  }

  async function loadModule(card) {
    const previousRequest = moduleRequests.get(card);
    previousRequest?.abort();
    const controller = new AbortController();
    moduleRequests.set(card, controller);
    const endpoint = card.dataset.endpoint;
    const state = card.querySelector("[data-module-state]");
    const content = card.querySelector("[data-module-content]");
    const updated = card.querySelector("[data-module-updated-at]");
    card.setAttribute("data-state", "loading");
    card.setAttribute("aria-busy", "true");
    state.setAttribute("role", "status");
    state.textContent = "加载中…";
    try {
      const response = await fetch(endpoint, {
        credentials: "same-origin", headers: { Accept: "application/json" }, signal: controller.signal,
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const payload = await response.json();
      if (payload?.status === "not_ready") {
        card.setAttribute("data-state", "empty");
        state.hidden = false;
        state.textContent = "暂无数据";
        content.replaceChildren();
        content.hidden = true;
        updated.textContent = updatedAt(payload);
        return;
      }
      const rendered = renderers[card.dataset.specModule]?.(payload);
      updated.textContent = updatedAt(payload);
      if (!rendered) {
        card.setAttribute("data-state", "empty");
        state.textContent = "暂无数据";
        content.replaceChildren();
        content.hidden = true;
        return;
      }
      content.replaceChildren(rendered);
      content.hidden = false;
      state.hidden = true;
      card.setAttribute("data-state", "ready");
    } catch (error) {
      if (error?.name === "AbortError") return;
      card.setAttribute("data-state", "error");
      state.hidden = false;
      state.setAttribute("role", "alert");
      state.textContent = "加载失败，请稍后重试；其他模块不受影响。";
      content.replaceChildren();
      content.hidden = true;
    } finally {
      if (moduleRequests.get(card) === controller) {
        card.setAttribute("aria-busy", "false");
      }
    }
  }


  cards.forEach(loadModule);
})();
