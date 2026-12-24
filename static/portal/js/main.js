const portalImageUrl = window.publishedImageUrl || (() => '');
const homeFetchCache = new URLSearchParams(location.search).has('home_retry') ? 'reload' : 'default';
async function fetchJson(url, controller = new AbortController()) {
  let timer = setTimeout(() => controller.abort(), 10000);
  const clearTimer = () => {
    if (timer === null) return;
    clearTimeout(timer);
    timer = null;
  };
  controller.signal.addEventListener("abort", clearTimer, { once: true });
  try {
    const resp = await fetch(url, { credentials: "same-origin", signal: controller.signal, cache: homeFetchCache });
    if (!resp.ok) throw new Error("数据读取未成功");
    return await resp.json();
  } finally {
    clearTimer();
    controller.signal.removeEventListener("abort", clearTimer);
  }
}

function getToastRoot() {
  return document.getElementById("toast-root");
}

function showToast(message, type) {
  const root = getToastRoot();
  if (!root) return;
  const el = document.createElement("div");
  const level = String(type || "info");
  const border =
    level === "success"
      ? "border-green-500"
      : level === "error"
      ? "border-red-500"
      : level === "warning"
      ? "border-yellow-500"
      : "border-blue-500";
  el.className = `bg-white shadow-lg rounded-lg px-4 py-3 border-l-4 ${border} text-slate-800 text-sm transition-opacity duration-200`;
  el.textContent = String(message || "");
  root.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    setTimeout(() => el.remove(), 220);
  }, 2600);
}

function escapeHtml(s) {
  if (s === null || s === undefined) return "";
  return String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function sanitizeHref(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  if (s === "-" || s === "#" || s.toLowerCase() === "javascript:void(0);" || s.toLowerCase().startsWith("javascript:")) return "";
  if (s.startsWith("/")) return s;
  try {
    const u = new URL(s);
    if (u.protocol === "http:" || u.protocol === "https:") return s;
  } catch (e) {}
  return "";
}

function getBilibiliThumbnailUrl(raw) {
  return portalImageUrl(sanitizeHref(raw));
}

// --- Homepage NGA preview: one invalidatable, non-modal session ---
const NGA_PREVIEW_CACHE = new Map();
let NGA_TOOLTIP_EL = null;
let NGA_TOOLTIP_CONTENT = null;
let NGA_TOOLTIP_CLOSE = null;
let NGA_PREVIEW_SESSION = null;
let NGA_PREVIEW_GENERATION = 0;
let NGA_TOOLTIP_HIDE_TIMER = null;
let NGA_PREVIEW_INTENT_TIMER = null;
let NGA_PREVIEW_INTENT_ROW = null;
let NGA_PREVIEW_HOVER_AFTER = 0;
let NGA_PREVIEW_BLOCKED_ROW = null;
let NGA_PREVIEW_POINTER_ROW = null;
let NGA_PREVIEW_GLOBALS_BOUND = false;
let NGA_PREVIEW_LAST_MOUSE_POINT = null;
let NGA_PREVIEW_DISMISSED_POINT = null;

function cancelNgaPreviewIntent() {
  if (NGA_PREVIEW_INTENT_TIMER !== null) clearTimeout(NGA_PREVIEW_INTENT_TIMER);
  NGA_PREVIEW_INTENT_TIMER = null;
  NGA_PREVIEW_INTENT_ROW = null;
}

function cancelNgaPreviewHide() {
  if (NGA_TOOLTIP_HIDE_TIMER !== null) clearTimeout(NGA_TOOLTIP_HIDE_TIMER);
  NGA_TOOLTIP_HIDE_TIMER = null;
}

function closeNgaPreview(restoreFocus = false) {
  const session = NGA_PREVIEW_SESSION;
  const returnFocus = restoreFocus && session?.trigger?.isConnected &&
    (NGA_TOOLTIP_EL?.contains(document.activeElement) || document.activeElement === session.trigger);
  NGA_PREVIEW_SESSION = null;
  NGA_PREVIEW_GENERATION++;
  cancelNgaPreviewIntent();
  cancelNgaPreviewHide();
  if (NGA_TOOLTIP_EL) NGA_TOOLTIP_EL.style.display = "none";
  if (!session) return;
  // Hiding an overlay can expose a different row without physical mouse motion.
  NGA_PREVIEW_DISMISSED_POINT = NGA_PREVIEW_LAST_MOUSE_POINT;
  NGA_PREVIEW_BLOCKED_ROW = NGA_PREVIEW_POINTER_ROW === session.row ? session.row : null;
  session.controller.abort();
  session.trigger?.setAttribute("aria-expanded", "false");
  // Outside clicks, scrolling and blur must not steal focus from the next target.
  if (returnFocus) {
    session.trigger.focus({ preventScroll: true });
  }
}

function hideNgaTooltipSoon() {
  if (!NGA_PREVIEW_SESSION || NGA_PREVIEW_SESSION.pinned) return;
  cancelNgaPreviewHide();
  NGA_TOOLTIP_HIDE_TIMER = setTimeout(() => closeNgaPreview(), 150);
}

function bindNgaPreviewGlobals() {
  if (NGA_PREVIEW_GLOBALS_BOUND || typeof window === "undefined") return;
  NGA_PREVIEW_GLOBALS_BOUND = true;
  document.addEventListener("pointermove", (ev) => {
    if (ev.pointerType === "mouse" && Number.isFinite(ev.clientX) && Number.isFinite(ev.clientY)) {
      NGA_PREVIEW_LAST_MOUSE_POINT = { x: ev.clientX, y: ev.clientY };
    }
  }, true);
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && NGA_PREVIEW_SESSION) {
      ev.preventDefault();
      closeNgaPreview(true);
    }
  });
  document.addEventListener("pointerdown", (ev) => {
    if (ev.pointerType === "touch") NGA_PREVIEW_HOVER_AFTER = Date.now() + 800;
    const session = NGA_PREVIEW_SESSION;
    if (!session?.trigger?.contains(ev.target) && !NGA_TOOLTIP_EL?.contains(ev.target)) closeNgaPreview();
  }, true);
  window.addEventListener("scroll", (ev) => {
    if (NGA_TOOLTIP_EL?.contains(ev.target)) return;
    NGA_PREVIEW_HOVER_AFTER = Date.now() + 400;
    closeNgaPreview();
  }, true);
  window.addEventListener("resize", () => closeNgaPreview());
  window.addEventListener("blur", () => closeNgaPreview());
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) closeNgaPreview();
  });
}

function ensureNgaTooltip() {
  if (NGA_TOOLTIP_EL) return NGA_TOOLTIP_EL;
  const el = document.createElement("div");
  el.id = "nga-hover-tooltip";
  el.className = "portal-nga-preview";
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-label", "主楼预览");
  el.style.display = "none";
  const header = document.createElement("div");
  header.className = "portal-nga-preview__header";
  const title = document.createElement("strong");
  title.textContent = "主楼预览";
  header.appendChild(title);
  const close = document.createElement("button");
  close.type = "button";
  close.className = "portal-nga-preview__close";
  close.textContent = "关闭";
  close.addEventListener("click", () => closeNgaPreview(true));
  header.appendChild(close);
  el.appendChild(header);
  const content = document.createElement("div");
  content.className = "portal-nga-preview__content";
  // Keyboard readers can focus/scroll the text without a modal focus trap.
  content.tabIndex = 0;
  el.appendChild(content);
  const hint = document.createElement("div");
  hint.className = "portal-nga-preview__hint";
  hint.textContent = "点击帖子标题可查看原帖";
  el.appendChild(hint);
  el.addEventListener("mouseenter", cancelNgaPreviewHide);
  el.addEventListener("mouseleave", hideNgaTooltipSoon);
  el.addEventListener("focusin", cancelNgaPreviewHide);
  el.addEventListener("focusout", (ev) => {
    if (!el.contains(ev.relatedTarget)) hideNgaTooltipSoon();
  });
  document.body.appendChild(el);
  NGA_TOOLTIP_EL = el;
  NGA_TOOLTIP_CONTENT = content;
  NGA_TOOLTIP_CLOSE = close;
  return el;
}

function positionNgaPreview(session) {
  const el = NGA_TOOLTIP_EL;
  const anchor = (session.pinned ? session.trigger : session.row) || session.row;
  const rect = anchor.getBoundingClientRect();
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const size = el.getBoundingClientRect();
  const left = Math.max(12, Math.min(rect.left, vw - size.width - 12));
  const top = rect.bottom + 8 + size.height <= vh - 12
    ? rect.bottom + 8 : Math.max(12, Math.min(rect.top - size.height - 8, vh - size.height - 12));
  el.style.left = `${left}px`;
  el.style.top = `${top}px`;
}

async function fetchNgaPreviewText(articleId, controller) {
  const id = Number(articleId || 0);
  if (!id) return "";
  if (NGA_PREVIEW_CACHE.has(id)) return NGA_PREVIEW_CACHE.get(id);
  const data = await fetchJson(`/portal/api/article/${id}/`, controller);
  // Abort can race with JSON parsing (and cached or already-resolved transports).
  if (controller.signal.aborted) return "";
  const raw = String(data?.data?.content || "").trim();
  const preview = raw.length > 900 ? raw.slice(0, 900).trim() + "..." : raw;
  NGA_PREVIEW_CACHE.set(id, preview);
  return preview;
}

function openNgaPreview(row, pinned) {
  if (!row.isConnected) return;
  cancelNgaPreviewIntent();
  cancelNgaPreviewHide();
  let session = NGA_PREVIEW_SESSION;
  if (session?.row === row) {
    if (pinned) {
      session.pinned = true;
      session.trigger?.setAttribute("aria-expanded", "true");
      positionNgaPreview(session);
      NGA_TOOLTIP_CLOSE.focus({ preventScroll: true });
    }
    return;
  }
  closeNgaPreview();
  const trigger = row.querySelector("[data-nga-preview-toggle]");
  session = { row, trigger, pinned, generation: NGA_PREVIEW_GENERATION, controller: new AbortController() };
  NGA_PREVIEW_SESSION = session;
  const tip = ensureNgaTooltip();
  trigger?.setAttribute("aria-expanded", "true");
  NGA_TOOLTIP_CONTENT.textContent = "正在读取主楼预览…";
  tip.style.display = "flex";
  positionNgaPreview(session);
  if (pinned) NGA_TOOLTIP_CLOSE.focus({ preventScroll: true });
  const current = () => NGA_PREVIEW_SESSION === session && session.generation === NGA_PREVIEW_GENERATION &&
    session.row.isConnected;
  fetchNgaPreviewText(row.getAttribute("data-nga-article-id"), session.controller).then((preview) => {
    if (!current() || session.controller.signal.aborted) return;
    NGA_TOOLTIP_CONTENT.textContent = preview || "暂无预览内容（可能需要配置 NGA Cookie 才能抓取主楼）";
    positionNgaPreview(session); // Never cancel a pending leave deadline on response.
  }).catch(() => {
    if (current()) {
      NGA_TOOLTIP_CONTENT.textContent = "预览暂时不可用，请稍后重试或点击帖子标题查看原帖";
      positionNgaPreview(session);
    }
  });
}

function bindNgaHoverTooltips(containerEl) {
  if (!containerEl) return;
  bindNgaPreviewGlobals();
  containerEl.querySelectorAll("[data-nga-article-id]").forEach((row) => {
    if (row.dataset?.ngaTooltipBound === "1") return;
    row.dataset.ngaTooltipBound = "1";
    row.addEventListener("pointerenter", (ev) => {
      NGA_PREVIEW_POINTER_ROW = row;
      if (ev.pointerType !== "mouse" || ev.sourceCapabilities?.firesTouchEvents ||
          typeof window === "undefined" || !window.matchMedia?.("(hover: hover) and (pointer: fine)").matches ||
          Date.now() < NGA_PREVIEW_HOVER_AFTER || NGA_PREVIEW_BLOCKED_ROW === row) return;
      if (NGA_PREVIEW_DISMISSED_POINT) {
        if (Math.abs(ev.clientX - NGA_PREVIEW_DISMISSED_POINT.x) <= 3 &&
            Math.abs(ev.clientY - NGA_PREVIEW_DISMISSED_POINT.y) <= 3) return;
        NGA_PREVIEW_DISMISSED_POINT = null;
      }
      if (NGA_PREVIEW_SESSION?.row === row) { cancelNgaPreviewHide(); return; }
      if (NGA_PREVIEW_SESSION?.pinned) return;
      closeNgaPreview();
      NGA_PREVIEW_INTENT_ROW = row;
      NGA_PREVIEW_INTENT_TIMER = setTimeout(() => openNgaPreview(row, false), 180);
    });
    row.addEventListener("pointerleave", () => {
      if (NGA_PREVIEW_POINTER_ROW === row) NGA_PREVIEW_POINTER_ROW = null;
      if (NGA_PREVIEW_BLOCKED_ROW === row) NGA_PREVIEW_BLOCKED_ROW = null;
      if (NGA_PREVIEW_INTENT_ROW === row) cancelNgaPreviewIntent();
      if (NGA_PREVIEW_SESSION?.row === row && !NGA_TOOLTIP_EL?.contains(document.activeElement)) hideNgaTooltipSoon();
    });
    const trigger = row.querySelector("[data-nga-preview-toggle]");
    trigger?.addEventListener("click", () => {
      if (NGA_PREVIEW_SESSION?.row === row && NGA_PREVIEW_SESSION.pinned) closeNgaPreview(true);
      else openNgaPreview(row, true);
    });
  });
}

function getFaviconSrc(it) {
  const p = String(it?.icon_path || "").trim();
  if (p) return p;
  return "/static/portal/favicons/default.svg";
}

function svgIcon(id, cls) {
  const safeId = String(id || "").replaceAll(/[^a-z0-9\-_]/gi, "");
  const c = cls ? escapeHtml(cls) : "";
  return `<svg class="${c}" aria-hidden="true"><use href="/static/portal/icons/icons.svg#${safeId}"></use></svg>`;
}

function getSearchQuery() {
  return String(PORTAL_STATE.query || "").trim().toLowerCase();
}

function matchItem(item, q, versionLabel = item?.source === "blizzard_tracker" ? item.game_version_label : "") {
  if (!q) return true;
  const parts = [
    item?.title,
    item?.title_cn,
    item?.source,
    versionLabel,
    item?.source === 'blizzard_tracker' ? item?.forum_category?.name : '',
    item?.author,
    item?.tag,
    item?.time,
    item?.publish_time,
    item?.published_at,
    item?.start_at,
    item?.end_at,
    item?.status,
    item?.url,
    item?.source_url,
    item?.dungeon,
    item?.dungeon_cn,
    item?.tank,
    item?.healer,
    Array.isArray(item?.dps) ? item.dps.join(" ") : item?.dps_json,
  ]
    .filter(Boolean)
    .map((v) => String(v).toLowerCase());
  return parts.some((v) => v.includes(q));
}

function filterItems(items, q) {
  if (!q) return items || [];
  return (items || []).filter((it) => matchItem(it, q));
}

function renderNgaDiscussion(it) {
  const title = escapeHtml(it.title || "无标题");
  const url = escapeHtml(sanitizeHref(it.url || it.source_url || ""));
  const link = url
    ? `<a class="nga-title portal-line-clamp-2" href="${url}" target="_blank" rel="noreferrer">${title}</a>`
    : `<span class="nga-title portal-line-clamp-2">${title}</span>`;
  const author = escapeHtml(it.author || "");
  const time = escapeHtml(String(it.time || it.publish_time || it.published_at || "").trim());
  const shortTime = time.replace(/^\d{4}-(\d{2}-\d{2})[ T](\d{2}:\d{2})(?::\d{2})?$/, "$1 $2");
  const count = Number(it.reply_count);
  const known = it.reply_count != null && it.reply_count !== "" && Number.isSafeInteger(count) && count >= 0;
  const label = known ? `${count} 回复` : "回复数未知";
  const replies = `${svgIcon("icon-chat", "nga-bubble")}<span>${known ? count : "—"}</span>`;
  const control = it.id
    ? `<button type="button" data-nga-preview-toggle aria-haspopup="dialog" aria-controls="nga-hover-tooltip"
         aria-expanded="false" aria-label="${label}，预览主楼：${title}" title="预览主楼">${replies}</button>`
    : `<span title="${label}">${replies}</span>`;
  return `<div class="nga-discussion"${it.id ? ` data-nga-article-id="${escapeHtml(it.id)}"` : ""}>
    <div class="nga-copy">
      ${link}
      <div class="nga-meta">
        ${author ? `<span title="${author}">${author}</span>` : ""}
        ${time ? `<time title="${time}" aria-label="${time}">${shortTime}</time>` : ""}
      </div>
    </div>
    <div class="nga-replies${known && count >= 50 ? " nga-popular" : ""}">${control}</div>
  </div>`;
}

function renderSimpleList(containerId, items, opts) {
  if (containerId === "nga-list") closeNgaPreview();
  const el = document.getElementById(containerId);
  if (!el) return;
  const query = getSearchQuery();
  const filtered = filterItems(items, query);
  if (!items || items.length === 0) {
    el.innerHTML = `<div class="text-slate-500">暂无数据</div>`;
    return;
  }
  if (!filtered.length) {
    el.innerHTML = `<div class="text-slate-500">无匹配结果</div>`;
    return;
  }
  const limit = typeof opts?.limit === "number" ? opts.limit : 12;
  if (containerId === "nga-list") {
    el.innerHTML = `<div class="nga-grid">${filtered.slice(0, limit).map(renderNgaDiscussion).join("")}</div>`;
    bindNgaHoverTooltips(el);
    return;
  }
  const showReplyBadge = opts?.showReplyBadge === true;
  const isArticleList = containerId === "blueposts-list" || containerId === "wowhead-list";
  const html = filtered
    .slice(0, limit)
    .map((it, idx) => {
      const title = escapeHtml(it.title || "");
      const titleCn = escapeHtml(it.title_cn || "");
      const displayTitle = titleCn || title;
      const rawUrl = it.url || it.source_url || "";
      const href = sanitizeHref(rawUrl);
      const url = escapeHtml(href);
      const source = escapeHtml(it.source || "");
      const author = escapeHtml(it.author || "");
      const time = escapeHtml((it.time || it.publish_time || it.published_at || "").replaceAll("\n", " ").trim());
      const replyCount = Number(it.reply_count || 0);
      const reply = showReplyBadge && replyCount > 0
        ? (() => {
            let badgeCls = "bg-slate-100 text-slate-700 border-slate-200";
            if (replyCount >= 500) badgeCls = "bg-rose-100 text-rose-800 border-rose-200";
            else if (replyCount >= 200) badgeCls = "bg-amber-100 text-amber-800 border-amber-200";
            else badgeCls = "bg-sky-100 text-sky-800 border-sky-200";
            return `<span class="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold border ${badgeCls}">${escapeHtml(replyCount)} 回复</span>`;
          })()
        : "";

      const parts = [];
      const channelBadge = renderBluepostChannelBadge(it);
      if (channelBadge) parts.push(channelBadge);
      if (source) parts.push(`<span class="inline-flex items-center gap-1">${svgIcon("icon-globe", "w-3.5 h-3.5 text-slate-400")}<span>${source}</span></span>`);
      if (author) parts.push(`<span class="inline-flex items-center gap-1">${svgIcon("icon-user", "w-3.5 h-3.5 text-slate-400")}<span>${author}</span></span>`);
      if (time) parts.push(`<span class="inline-flex items-center gap-1">${svgIcon("icon-clock", "w-3.5 h-3.5 text-slate-400")}<span>${time}</span></span>`);
      if (reply) parts.push(reply);
      const meta = parts.join("");

      const divider = idx === 0 ? "" : "border-t border-slate-100";

      const articleId = it.id;
      const articleLink = isArticleList && articleId ? `/portal/article/${articleId}/` : "";
      const externalLinkIcon = href ? `<a href="${url}" target="_blank" rel="noreferrer" class="shrink-0 inline-flex items-center text-slate-400 hover:text-indigo-600" title="查看原文">${svgIcon("icon-globe", "w-3.5 h-3.5")}</a>` : "";
      const titleClampCls = isArticleList ? "portal-line-clamp-1" : "portal-line-clamp-2";

      let titleHtml;
      if (articleLink) {
        if (titleCn && title) {
          titleHtml = `<div class="block">
            <div class="flex items-start gap-1 min-w-0">
              <a class="min-w-0 flex-1 font-medium text-slate-900 hover:text-indigo-700 ${titleClampCls}" href="${escapeHtml(articleLink)}">${titleCn}</a>
              ${externalLinkIcon}
            </div>
            <a class="block hover:text-indigo-700 text-xs text-slate-500 mt-0.5 portal-line-clamp-1" href="${escapeHtml(articleLink)}">${title}</a>
          </div>`;
        } else {
          titleHtml = `<div class="flex items-start gap-1 min-w-0">
            <a class="min-w-0 flex-1 text-slate-900 hover:text-indigo-700 font-medium ${titleClampCls}" href="${escapeHtml(articleLink)}">${title}</a>
            ${externalLinkIcon}
          </div>`;
        }
      } else if (url) {
        titleHtml = `<a class="block text-slate-900 hover:text-indigo-700 font-medium ${titleClampCls}" href="${url}" target="_blank" rel="noreferrer">${title}</a>`;
      } else {
        titleHtml = `<span class="block text-slate-900 font-medium ${titleClampCls}">${title}</span>`;
      }

      return `<div class="py-2 ${divider}">
        ${titleHtml}
        ${meta ? `<div class="mt-1 text-xs text-slate-500 flex flex-wrap items-center gap-x-2 gap-y-1">${meta}</div>` : ""}
      </div>`;
    })
    .join("");

  el.innerHTML = html;
}

function renderSkeleton(containerId, lines = 8) {
  if (containerId === "nga-list") closeNgaPreview();
  const el = document.getElementById(containerId);
  if (!el) return;
  const blocks = [];
  for (let i = 0; i < lines; i++) {
    blocks.push(`<div class="portal-skeleton h-4 mb-3"></div>`);
  }
  el.innerHTML = `<div class="mt-2">${blocks.join("")}</div>`;
}

async function loadTools() {
  const topEl = document.getElementById("topbar-tools");
  const gridEl = document.getElementById("tools-nav");
  if (!topEl && !gridEl) return;
  try {
    const [navigationData, toolsData] = await Promise.all([
      typeof window.getPortalNavigationData === "function"
        ? window.getPortalNavigationData()
        : fetchJson("/portal/api/navigation/").then((payload) => payload?.data),
      typeof window.getPortalToolsData === "function"
        ? window.getPortalToolsData()
        : fetchJson("/portal/api/tools/").then((payload) => payload?.data),
    ]);
    const navigationItems = Array.isArray(navigationData?.items) ? navigationData.items : [];
    const items = Array.isArray(toolsData?.items) ? toolsData.items : [];
    const navigationCategories = Array.isArray(navigationData?.categories) ? navigationData.categories : [];
    const toolCategories = Array.isArray(toolsData?.categories) ? toolsData.categories : [];
    const iconKeys = new Set(["calendar", "newspaper", "chart", "tools", "chat", "video", "refresh", "globe"]);
    const iconHtml = (key, className = "") => {
      const safeKey = iconKeys.has(String(key || "")) ? String(key) : "globe";
      return `<svg class="${escapeHtml(className)}" aria-hidden="true"><use href="/static/portal/icons/icons.svg#icon-${safeKey}"></use></svg>`;
    };
    const linkAttrs = (item) => {
      const href = sanitizeHref(item?.url || "");
      if (!href) return { href: "", attrs: "" };
      const external = /^https?:\/\//i.test(href) && !href.startsWith(window.location.origin);
      let attrs = item?.open_in_new_tab && external ? ' target="_blank" rel="noreferrer"' : "";
      const sectionId = href.startsWith("/#") ? href.slice(2) : (href.startsWith("#") ? href.slice(1) : "");
      if (/^[A-Za-z][\w-]*$/.test(sectionId)) {
        attrs += ` data-portal-section="${escapeHtml(sectionId)}"`;
      }
      return { href: escapeHtml(href), attrs };
    };
    const orderedCategoryKeys = (sourceItems, categories) => {
      const present = new Set(sourceItems.map((item) => String(item?.category || "tools")));
      const ordered = categories.map((item) => String(item.key || "")).filter((key) => present.has(key));
      sourceItems.forEach((item) => {
        const key = String(item?.category || "tools");
        if (!ordered.includes(key)) ordered.push(key);
      });
      return ordered;
    };
    if (topEl) {
      if (!navigationItems.length) {
        topEl.innerHTML = `<div class="portal-guide-empty">暂无分类入口，可在后台“首页导航”中添加。</div>`;
      } else {
        const categoryByKey = new Map(navigationCategories.map((item) => [String(item.key || ""), item]));
        const managementUrl = document.getElementById("portal-primary-nav")?.dataset.simulationManagementUrl;
        topEl.innerHTML = orderedCategoryKeys(navigationItems, navigationCategories).map((key) => {
          const groupItems = navigationItems.filter((item) => String(item?.category || "tools") === key);
          const meta = categoryByKey.get(key) || { name: key, description: "自定义入口", icon_key: "globe" };
          const blocks = [];
          for (const item of groupItems) {
            const title = item.subheading || "";
            if (!blocks.length || title !== blocks[blocks.length - 1].title) blocks.push({ title, items: [] });
            blocks[blocks.length - 1].items.push(item);
          }
          const renderLink = (item, compact) => {
            const { href, attrs } = linkAttrs(item);
            const badgeTone = item?.badge_tone === "new" ? " is-new" : "";
            const badge = item.badge ? `<span class="portal-guide-link-badge${badgeTone}">${escapeHtml(item.badge)}</span>` : "";
            const name = escapeHtml(item.name || "未命名入口");
            const desc = escapeHtml(item.desc || "打开站内页面");
            if (compact) {
              return href ? `<a class="portal-guide-child" href="${href}"${attrs}>${name}<span aria-hidden="true">›</span></a>`
                : `<span class="portal-guide-child">${name}</span>`;
            }
            const arrow = item.url === "/portal/simc-benchmarks/" ? "查看全部 →" : "→";
            const content = `<span class="portal-guide-link-copy"><strong>${name}</strong><small>${desc}</small></span>${badge}<span class="portal-guide-link-arrow" aria-hidden="true">${arrow}</span>`;
            return href
              ? `<a class="portal-guide-link" href="${href}"${attrs}>${content}</a>`
              : `<span class="portal-guide-link is-disabled">${content}</span>`;
          };
          const links = blocks.map((block) => {
            const content = block.items.map((item) => renderLink(item, !!block.title)).join("");
            return block.title
              ? `<div class="portal-guide-subgroup" role="group" aria-label="${escapeHtml(block.title)}"><div class="portal-guide-subtitle">${escapeHtml(block.title)}</div><div class="portal-guide-children">${content}</div></div>`
              : content;
          }).join("");
          const management = groupItems.some((item) => item.url === "/portal/simc-reference/") && managementUrl
            ? `<a class="portal-guide-manage" href="${escapeHtml(managementUrl)}">模拟数据管理</a>` : "";
          return `<section class="portal-guide-group" data-guide-category="${escapeHtml(key)}">
            <div class="portal-guide-group-head">
              <span class="portal-guide-group-icon">${iconHtml(meta.icon_key)}</span>
              <span class="portal-guide-heading"><strong>${escapeHtml(meta.name || key)}</strong><small>${escapeHtml(meta.description || "")}</small></span>${management}
            </div>
            <div class="portal-guide-links">${links}</div>
          </section>`;
        }).join("");
      }
    }
    if (gridEl) {
      if (!items.length) {
        gridEl.innerHTML = `<div class="portal-tools-empty">暂无外部快捷链接，可在后台“数据库 → 外部快捷链接”中新增。</div>`;
      } else {
        const categoryByKey = new Map(toolCategories.map((item) => [String(item.key || ""), item]));
        gridEl.innerHTML = orderedCategoryKeys(items, toolCategories).map((key) => {
          const groupItems = items.filter((item) => String(item?.category || "tools") === key).slice(0, 120);
          const meta = categoryByKey.get(key) || { name: key, description: "自定义入口", icon_key: "globe" };
          const rows = groupItems.map((item) => {
            const { href, attrs } = linkAttrs(item);
            const name = escapeHtml(item.name || "未命名入口");
            const desc = escapeHtml(item.desc || "");
            const iconPath = escapeHtml(portalImageUrl(getFaviconSrc(item)));
            const visual = item.icon_key
              ? iconHtml(item.icon_key, "portal-tool-row-svg")
              : `<img src="${iconPath}" alt="" loading="lazy" onerror="this.hidden=true">`;
            const badgeTone = item?.badge_tone === "new" ? " is-new" : "";
            const badge = item.badge ? `<span class="portal-tool-row-badge${badgeTone}">${escapeHtml(item.badge)}</span>` : "";
            const content = `<span class="portal-tool-row-icon">${visual}</span><span class="portal-tool-row-copy"><strong>${name}</strong>${desc ? `<small>${desc}</small>` : ""}</span>${badge}<span class="portal-tool-row-arrow" aria-hidden="true">→</span>`;
            return href
              ? `<a class="portal-tool-row" href="${href}"${attrs}>${content}</a>`
              : `<div class="portal-tool-row is-disabled">${content}</div>`;
          }).join("");
          return `<section class="portal-tool-group">
            <header><span class="portal-tool-group-icon">${iconHtml(meta.icon_key)}</span><span><strong>${escapeHtml(meta.name || key)}</strong><small>${escapeHtml(meta.description || "")}</small></span><em>${groupItems.length} 个入口</em></header>
            <div class="portal-tool-list">${rows}</div>
          </section>`;
        }).join("");
      }
    }
  } catch (e) {
    if (topEl) topEl.innerHTML = `<div class="text-xs text-slate-500">加载失败</div>`;
    if (gridEl) gridEl.innerHTML = `<div class="text-slate-500">加载失败</div>`;
  }
}

const SECTION_MAP = {
  blueposts: { url: "/portal/api/blueposts/", listId: "blueposts-list", homeNews: true },
  blizzard_cn: { url: "/portal/api/exwind/latest/?source=blizzard_cn", listId: "blizzard_cn-list", homeNews: true },
  exwind: { url: "/portal/api/exwind/latest/?source=exwind", listId: "exwind-list", homeNews: true },
  nga_preview: { url: "/portal/api/exwind/latest/?source=nga_preview", listId: "nga_preview-list", homeNews: true },
  wowhead: { url: "/portal/api/wowhead/latest/", listId: "wowhead-list", homeNews: true },
  icy_veins: { url: "/portal/api/icy-veins/latest/", listId: "icy_veins-list", homeNews: true },
  today_in_wow: { url: "/portal/api/today-in-wow/latest/" },
  daily_report: { url: "/portal/api/daily-report/latest/" },
  nga: { url: "/portal/api/nga-hot/", listId: "nga-list" },
  events: { url: "/portal/api/events/", listId: "events-list" },
  videos: { url: "/portal/api/videos/", listId: "videos-list", tagsId: "videos-tags" },
  mplus_cutoffs: { url: "/portal/api/mplus/cutoff/", listId: "mplus-cutoffs" },
  mplus_rankings: { url: "/portal/api/mplus/rankings/", listId: "mplus-rankings" },
  peak_spec_rankings: { url: "/portal/api/peak/spec-rankings/", listId: "peak-spec-rankings" },
};

const HOME_NEWS_VERSIONS = {test: "测试服", retail: "正式服", forever: "无限服", other: "其他"};
const HOME_NEWS_VERSION_KEYS = Object.keys(HOME_NEWS_VERSIONS);
const HOME_NEWS_VERSION_PREF = "wowdaily:home-news:versions:v1";

const PORTAL_STATE = {
  query: "",
  todaySourcesSettled: {},
  todayUpdates: [],
  todayUpdatesSettled: false,
  todayExpanded: false,
  dataBySection: {},
  videoTags: [],
  activeVideoTag: "",
  activeVideoIndex: 0,
  disposeVideoShowcase: null,
  activeDungeon: "",
  mplusRankingsPayload: null,
  sectionRequests: {},
  sectionFailures: {},
  mplusCutoffsMeta: { season: "", updated_at: "" },
  homeNews: { preset: 3, range: null, versions: loadHomeNewsVersions(), status: {}, snapshots: {}, bound: false },
  searchBound: false,
  dailyReport: null,
  wowToday: null,
};

const WOW_TODAY_PREF_KEY = "wowdaily:today-in-wow:preferences:v1";

function loadWowTodayPreferences() {
  try {
    const parsed = JSON.parse(localStorage.getItem(WOW_TODAY_PREF_KEY) || "{}");
    return {
      version: 1,
      hiddenModules: Array.isArray(parsed.hiddenModules)
        ? parsed.hiddenModules.filter((value) => typeof value === "string")
        : [],
    };
  } catch (_error) {
    return { version: 1, hiddenModules: [] };
  }
}

function saveWowTodayPreferences(preferences) {
  try {
    localStorage.setItem(WOW_TODAY_PREF_KEY, JSON.stringify({
      version: 1,
      hiddenModules: Array.from(new Set(preferences.hiddenModules || [])),
    }));
  } catch (_error) {
    // 无痕模式或禁用本地存储时仍可在当前页面使用默认显示。
  }
}

function formatWowTodayTime(timestamp) {
  const value = Number(timestamp || 0);
  if (!Number.isFinite(value) || value <= 0) return "";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(new Date(value * 1000));
  } catch (_error) {
    return "";
  }
}

function wowTodayItemMeta(item) {
  const values = [];
  const startsAt = formatWowTodayTime(item?.starts_at);
  const endsAt = formatWowTodayTime(item?.ends_at);
  if (startsAt && endsAt) values.push(`${startsAt} 至 ${endsAt}`);
  else if (endsAt) values.push(`结束于 ${endsAt}`);
  else if (startsAt) values.push(`开始于 ${startsAt}`);
  if (Number(item?.quantity || 0) > 0) values.push(`上限 ${Number(item.quantity)}`);
  return values.join(" · ");
}

function renderWowTodayItem(item, moduleKind, showIcon = true) {
  const name = escapeHtml(item?.name || "今日内容");
  const icon = showIcon ? sanitizeHref(item?.icon_url || "") : "";
  const iconLabel = escapeHtml(item?.icon_label || "");
  const meta = escapeHtml(wowTodayItemMeta(item));
  const value = escapeHtml(item?.value || "");
  const title = `<span class="portal-tiw-item-name">${name}</span>`;
  const iconHtml = icon
    ? `<img class="portal-tiw-item-icon" src="${escapeHtml(portalImageUrl(icon))}" alt="" loading="lazy">`
    : "";
  const tokenValue = moduleKind === "token" && value
    ? `<span class="portal-tiw-item-value">${value} 金币</span>`
    : "";
  return `<li class="portal-tiw-item">
    ${iconHtml}
    <span class="portal-tiw-item-copy">
      ${title}
      ${iconLabel ? `<span class="portal-tiw-item-note">${iconLabel}</span>` : ""}
      ${meta ? `<span class="portal-tiw-item-note">${meta}</span>` : ""}
    </span>
    ${tokenValue}
  </li>`;
}

function wowTodayModulePreferenceKey(sectionKey, module) {
  const key = String(module?.key || "");
  return String(module?.preference_key || `${sectionKey}/${key}`);
}

function wowTodayModuleIsHidden(sectionKey, module, hidden) {
  const legacyKey = String(module?.key || "");
  return hidden.has(wowTodayModulePreferenceKey(sectionKey, module)) || hidden.has(legacyKey);
}

function renderWowTodayModule(module, hidden, sectionKey) {
  const key = String(module?.key || "");
  if (!key || wowTodayModuleIsHidden(sectionKey, module, hidden)) return "";
  const moduleName = escapeHtml(module?.name || "今日内容");
  const items = Array.isArray(module?.items) ? module.items : [];
  // 轮换任务和地下堡的图标未同步至 OSS，仅展示名称与详情。
  const showIcon = !/(?:^|-)(?:notable-world-quests|bountiful-delves)$/.test(key);
  const rows = items.map((item) => renderWowTodayItem(item, module?.kind, showIcon)).join("");
  const metrics = module?.metrics || {};
  const defeated = Number(metrics.defeated_bosses || 0);
  const total = Number(metrics.total_bosses || 0);
  const guilds = Number(metrics.top_guild_count || 0);
  const metricHtml = total > 0
    ? `<div class="portal-tiw-progress"><strong>${defeated} / ${total}</strong><span>首领已击败${guilds ? ` · ${guilds} 家顶尖公会` : ""}</span><span class="portal-tiw-progress-bar"><i style="width:${Math.min(100, Math.max(0, defeated / total * 100))}%"></i></span></div>`
    : "";
  const heading = `<span>${moduleName}</span>`;
  const moduleClasses = [
    "portal-tiw-module",
    total > 0 ? "portal-tiw-module--progress" : "",
    module?.kind === "token" ? "portal-tiw-module--token" : "",
    items.length >= 6 ? "portal-tiw-module--dense" : "",
    items.length <= 1 && total <= 0 ? "portal-tiw-module--compact" : "",
  ].filter(Boolean).join(" ");
  return `<article class="${moduleClasses}" data-tiw-module="${escapeHtml(key)}">
    <div class="portal-tiw-module-head">
      <h4>${heading}</h4>
    </div>
    ${metricHtml}
    ${rows ? `<ul class="portal-tiw-items">${rows}</ul>` : ""}
  </article>`;
}

function renderWowTodaySection(section, hidden) {
  const sectionKey = String(section?.key || "");
  const visibleModules = (section?.modules || [])
    .filter((module) => !wowTodayModuleIsHidden(sectionKey, module, hidden));
  const renderedModules = visibleModules.map((module) => renderWowTodayModule(module, hidden, sectionKey)).filter(Boolean);
  if (!renderedModules.length) return "";
  const sectionName = escapeHtml(section?.name || "当前版本");
  const compactClass = renderedModules.length === 1 ? " portal-tiw-section--compact" : "";
  const pairClass = renderedModules.length === 2 ? " portal-tiw-section--pair" : "";
  const progressClass = visibleModules.some((module) => Number(module?.metrics?.total_bosses || 0) > 0)
    ? " portal-tiw-section--progress"
    : "";
  return `<section class="portal-tiw-section${compactClass}${pairClass}${progressClass}">
    <div class="portal-tiw-section-head">
      <h3>${sectionName}</h3>
      <span>${renderedModules.length} 项内容</span>
    </div>
    <div class="portal-tiw-section-grid">${renderedModules.join("")}</div>
  </section>`;
}

function renderWowTodaySettings(sections, hidden) {
  const groups = sections.map((section) => {
    const controls = (section.modules || []).map((module) => {
      const key = String(module?.key || "");
      const preferenceKey = wowTodayModulePreferenceKey(String(section?.key || ""), module);
      if (!key) return "";
      return `<label class="portal-tiw-setting-option">
        <input type="checkbox" data-tiw-setting="${escapeHtml(preferenceKey)}" data-tiw-setting-legacy="${escapeHtml(key)}" ${wowTodayModuleIsHidden(String(section?.key || ""), module, hidden) ? "" : "checked"}>
        <span>${escapeHtml(module?.name || key)}</span>
      </label>`;
    }).join("");
    return controls ? `<fieldset><legend>${escapeHtml(section?.name || "其他")}</legend>${controls}</fieldset>` : "";
  }).join("");
  return `<details class="portal-tiw-settings">
    <summary aria-label="自定义今日内容显示">自定义显示</summary>
    <div class="portal-tiw-settings-panel">
      <div class="portal-tiw-settings-title"><strong>选择显示内容</strong><button type="button" data-tiw-reset>全部显示</button></div>
      <div class="portal-tiw-settings-groups">${groups}</div>
      <div class="portal-tiw-settings-foot">设置只保存在当前浏览器</div>
    </div>
  </details>`;
}

function bindWowTodaySettings(container) {
  if (!container || container.dataset.settingsBound === "1") return;
  container.dataset.settingsBound = "1";
  container.addEventListener("change", (event) => {
    const input = event.target.closest("[data-tiw-setting]");
    if (!input) return;
    const preferences = loadWowTodayPreferences();
    const hidden = new Set(preferences.hiddenModules);
    const key = input.getAttribute("data-tiw-setting") || "";
    const legacyKey = input.getAttribute("data-tiw-setting-legacy") || "";
    if (input.checked) {
      hidden.delete(key);
      hidden.delete(legacyKey);
    }
    else hidden.add(key);
    saveWowTodayPreferences({ hiddenModules: Array.from(hidden) });
    renderWowTodayPanel();
  });
  container.addEventListener("click", (event) => {
    const reset = event.target.closest("[data-tiw-reset]");
    if (!reset) return;
    event.preventDefault();
    saveWowTodayPreferences({ hiddenModules: [] });
    renderWowTodayPanel();
  });
}

function renderWowTodayPanel() {
  const container = document.getElementById("wow-today-panel");
  if (!container) return;
  const payload = PORTAL_STATE.wowToday || PORTAL_STATE.dataBySection.today_in_wow;
  if (!payload || !Array.isArray(payload.sections)) {
    container.dataset.state = "empty";
    const message = PORTAL_STATE.sectionFailures.today_in_wow ? "今日内容暂时无法读取，请稍后刷新。" : "今日内容正在准备中";
    container.innerHTML = `<div class="portal-tiw-loading">${message}</div>`;
    return;
  }
  const preferences = loadWowTodayPreferences();
  const hidden = new Set(preferences.hiddenModules);
  const sections = payload.sections
    .map((section) => renderWowTodaySection(section, hidden))
    .join("");
  const settings = renderWowTodaySettings(payload.sections, hidden);
  const missing = Number(payload.translation_missing || 0);
  container.dataset.state = "ready";
  container.innerHTML = `<div class="portal-tiw-head">
    <div class="portal-tiw-heading">
      <span class="portal-tiw-mark" aria-hidden="true"></span>
      <div><h2>今日魔兽</h2><p>北美 · 正式服 · ${escapeHtml(payload.expansion_name || "当前版本")} · ${escapeHtml(payload.snapshot_date || "")}</p></div>
    </div>
    <div class="portal-tiw-actions">
      ${missing ? `<span class="portal-tiw-translation-note">${missing} 条新内容等待中文化</span>` : ""}
      ${settings}
      <span class="portal-tiw-source">来源：Wowhead</span>
    </div>
  </div>
  ${sections ? `<div class="portal-tiw-sections" aria-label="今日魔兽内容模块">${sections}</div>` : `<div class="portal-tiw-empty">当前配置隐藏了全部模块，可在“自定义显示”中重新开启。</div>`}`;
  bindWowTodaySettings(container);
  container.querySelectorAll('.portal-tiw-item-icon').forEach((image) => {
    image.addEventListener('error', () => { image.hidden = true; }, {once: true});
  });
}

function firstMatchingHomeNews(sectionKey) {
  const items = PORTAL_STATE.dataBySection[sectionKey];
  const query = getSearchQuery();
  if (PORTAL_STATE.homeNews.status[sectionKey] === "pending") return null;
  return Array.isArray(items) ? items.find(item => matchesHomeNews(item, query)) : null;
}

function renderBluepostChannelBadge(item) {
  if (item?.source !== 'blizzard_tracker' || !item.game_version_label) return '';
  return renderVersionBadge(item.game_version, item.game_version_label, item.forum_category?.name);
}

function renderVersionBadge(version, label, category) {
  const tooltip = category ? ` title="${escapeHtml(category)}"` : '';
  return `<span class="bluepost-channel-badge" data-game-version="${escapeHtml(version || '')}"${tooltip}>[${escapeHtml(label)}]</span>`;
}

function getItemTitle(it) {
  const title = String(it?.title || it?.name || it?.headline || "").trim();
  return it?.source === 'blizzard_tracker' && it?.game_version_label
    ? `[${String(it.game_version_label)}] ${title}` : title;
}

function getItemUrl(it) {
  return sanitizeHref(it?.url || it?.source_url || it?.link || "");
}

function makeTodayChip(label, text, targetSectionId, mutedText, url, channelItem = null) {
  const safeLabel = escapeHtml(label);
  const safeText = escapeHtml(text || "");
  const safeTarget = escapeHtml(targetSectionId || "");
  const safeMuted = mutedText ? `<span class="portal-today-chip-muted">${escapeHtml(mutedText)}</span>` : "";
  const channelBadge = channelItem ? renderHomeNewsBadge(channelItem) : "";
  const inner = `<span class="portal-today-chip-label">${safeLabel}</span><span class="portal-today-chip-text">${channelBadge}${channelBadge ? " " : ""}${safeText}</span>${safeMuted}`;
  if (url) return `<a class="portal-today-chip" href="${escapeHtml(sanitizeHref(url))}" title="${escapeHtml(`${label} · ${text}`)}">${inner}</a>`;
  return `<button type="button" class="portal-today-chip" data-today-target="${safeTarget}">${inner}</button>`;
}

function normalizeTodayTitle(text) {
  return String(text || "")
    .toLowerCase()
    .replace(/https?:\/\/\S+/g, "")
    .replace(/[\s\u3000\-_:：|｜/\\()[\]【】「」『』,，.。!！?？"'“”‘’]+/g, "")
    .trim();
}

function todayTitleLooksDuplicate(a, b) {
  const left = normalizeTodayTitle(a);
  const right = normalizeTodayTitle(b);
  if (!left || !right) return false;
  if (left === right) return true;
  const minLen = Math.min(left.length, right.length);
  if (minLen < 10) return false;
  if (left.includes(right) || right.includes(left)) return true;
  const prefixLen = Math.min(16, minLen);
  return left.slice(0, prefixLen) === right.slice(0, prefixLen);
}

function todayFormatScore(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n.toFixed(2) : "--";
}

function bindTodayStripNavigation() {
  const el = document.getElementById("portal-today-strip-items");
  if (!el || el.dataset.boundTodayNav === "1") return;
  el.dataset.boundTodayNav = "1";
  el.addEventListener("click", (ev) => {
    const chip = ev.target.closest("[data-today-target]");
    if (!chip) return;
    const targetId = chip.getAttribute("data-today-target") || "";
    scrollToPortalSectionById(targetId);
  });
}

function renderDailyReportCard() {
  const el = document.getElementById("featured-news-card");
  if (!el) return;
  const report = PORTAL_STATE.dailyReport || PORTAL_STATE.dataBySection.daily_report || null;
  if (!report || !report.url) {
    const message = PORTAL_STATE.sectionFailures.daily_report ? "日报暂时无法读取，请稍后刷新。"
      : PORTAL_STATE.todaySourcesSettled.daily_report ? "今日日报正在准备中" : "正在加载魔兽世界日报...";
    el.innerHTML = `<article class="portal-daily-report-card portal-daily-report-card-loading">
      <div class="portal-daily-report-kicker">最新日报</div>
      <div class="portal-daily-report-main">
        <div class="portal-daily-report-title">${message}</div>
        <div class="portal-daily-report-meta">汇总赛季参与、当日新闻、活动日历与冲分参考</div>
      </div>
    </article>`;
    return;
  }

  const sections = Array.isArray(report.sections) ? report.sections : [];
  const sectionBadges = sections
    .filter((x) => Number(x?.count || 0) > 0)
    .map((x) => `<span class="portal-daily-report-badge"><span>${escapeHtml(x.label || x.title || x.key || "板块")}</span><strong>${escapeHtml(x.count)}</strong></span>`)
    .join("");
  const sectionCount = sections.filter((x) => Number(x?.count || 0) > 0).length;
  const weekly = report.edition?.kind === "wednesday_weekly";
  const title = escapeHtml(report.title || "魔兽世界日报");
  const reportDate = weekly
    ? escapeHtml(`${report.edition.period_start || ""}—${report.edition.period_end || ""}`)
    : escapeHtml(report.report_date || "");
  const generatedAt = escapeHtml(report.generated_at || report.updated_at || "");
  const url = escapeHtml(sanitizeHref(report.url) || report.url || "#");
  const currentUrl = escapeHtml(sanitizeHref(report.current_url) || sanitizeHref(report.url) || "#");
  const metaParts = [];
  if (reportDate) metaParts.push(`<span>${reportDate}</span>`);
  if (sectionCount) metaParts.push(`<span>${sectionCount} 个板块</span>`);
  if (generatedAt) metaParts.push(`<span>生成 ${generatedAt}</span>`);
  const meta = metaParts.join(`<span class="portal-daily-report-dot">/</span>`);

  el.innerHTML = `<article class="portal-daily-report-card">
    <div class="portal-daily-report-kicker">${weekly ? "周三周报" : "最新日报"}</div>
    <div class="portal-daily-report-main">
      <a class="portal-daily-report-title" href="${url}" target="_blank" rel="noreferrer">${title}</a>
      ${meta ? `<div class="portal-daily-report-meta">${meta}</div>` : ""}
      ${sectionBadges ? `<div class="portal-daily-report-sections">${sectionBadges}</div>` : ""}
    </div>
    <div class="portal-daily-report-actions">
      <a class="portal-daily-report-open" href="${currentUrl}" target="_blank" rel="noreferrer">${weekly ? "阅读周报" : "当日日报"}</a>
    </div>
  </article>`;
}

function renderTodayStrip() {
  const el = document.getElementById("portal-today-strip-items");
  if (!el) return;
  bindTodayStripNavigation();
  const candidates = [];

  const cutoffItems = Array.isArray(PORTAL_STATE.dataBySection.mplus_cutoffs) ? PORTAL_STATE.dataBySection.mplus_cutoffs : [];
  const cnCutoff = cutoffItems.find((it) => String(it?.region || "").toLowerCase() === "cn" || it?.region_name === "国服");
  if (cnCutoff) {
    candidates.push({
      label: "大秘境分数",
      text: `国服 1% ${todayFormatScore(cnCutoff.cutoff_1)}`,
      target: "section-mplus-cutoffs",
      muted: "",
      priority: 10,
      dedupeText: "mplus-cn-cutoff",
    });
  }

  const bluepost = firstMatchingHomeNews("blueposts");
  if (bluepost && getItemTitle(bluepost)) {
    candidates.push({
      label: "蓝帖速递",
      text: String(bluepost.title || bluepost.name || bluepost.headline || "").trim(),
      channelItem: bluepost,
      target: "section-news",
      muted: bluepost.published_at || bluepost.time_ago || "",
      priority: 30,
      dedupeText: getItemTitle(bluepost),
    });
  }

  const news = firstMatchingHomeNews("exwind");
  if (news && getItemTitle(news)) {
    candidates.push({
      label: "新闻资讯",
      text: getItemTitle(news),
      channelItem: news,
      target: "section-news",
      muted: news.source || news.published_at || "",
      priority: 35,
      dedupeText: getItemTitle(news),
    });
  }

  const wowheadNews = firstMatchingHomeNews("wowhead");
  if (wowheadNews && getItemTitle(wowheadNews)) {
    candidates.push({
      label: "Wowhead 新闻",
      text: getItemTitle(wowheadNews),
      channelItem: wowheadNews,
      target: "section-news",
      muted: "Wowhead",
      priority: 40,
      dedupeText: getItemTitle(wowheadNews),
    });
  }

  const videos = PORTAL_STATE.dataBySection.videos;
  const video = Array.isArray(videos) && videos.length ? videos[0] : null;
  if (video && getItemTitle(video)) {
    candidates.push({
      label: "视频攻略",
      text: getItemTitle(video),
      target: "section-videos",
      muted: video.author || video.up_name || "",
      priority: 50,
      dedupeText: getItemTitle(video),
    });
  }

  const picked = [];
  candidates
    .sort((a, b) => a.priority - b.priority)
    .forEach((item) => {
      if (picked.length >= 4) return;
      const duplicate = picked.some((existing) => todayTitleLooksDuplicate(existing.dedupeText, item.dedupeText));
      if (!duplicate) picked.push(item);
    });

  // 仅展示有真实变化摘要的今日更新，不将“已同步”状态冒充重点。
  PORTAL_STATE.todayUpdates.filter((item) => item.status === 'today' && item.headline?.trim()).forEach((item, index) => {
    picked.push({ label: item.label, text: item.headline, url: item.url,
      muted: '今日', priority: 20 + index / 10 });
  });
  picked.sort((a, b) => a.priority - b.priority);

  if (!picked.length) {
    const settled = ['blueposts', 'exwind', 'wowhead', 'videos', 'mplus_cutoffs']
      .every((key) => PORTAL_STATE.todaySourcesSettled[key]) && PORTAL_STATE.todayUpdatesSettled;
    el.innerHTML = settled ? '' : `<span class="portal-today-strip-empty">正在加载今日重点…</span>`;
    document.getElementById('portal-today-strip').hidden = settled;
    return;
  }
  document.getElementById('portal-today-strip').hidden = false;
  const visible = PORTAL_STATE.todayExpanded ? picked : picked.slice(0, 6);
  el.innerHTML = visible.map((item) => makeTodayChip(item.label, item.text, item.target, item.muted, item.url, item.channelItem)).join("");
  if (picked.length > 6) {
    el.insertAdjacentHTML('beforeend', `<button type="button" class="portal-today-more" aria-expanded="${PORTAL_STATE.todayExpanded}">${PORTAL_STATE.todayExpanded ? '收起' : `另 ${picked.length - 6} 条重点`}</button>`);
    el.querySelector('.portal-today-more').addEventListener('click', () => {
      PORTAL_STATE.todayExpanded = !PORTAL_STATE.todayExpanded;
      renderTodayStrip();
    });
  }
}

const HOME_NEWS_SOURCE_NAMES = {
  blizzard_tracker: "Blizzard Tracker", blizzard_cn: "魔兽世界中国",
  exwind: "Exwind", nga: "NGA", wowhead: "Wowhead", icy_veins: "Icy Veins",
};

function loadHomeNewsVersions() {
  try {
    const saved = JSON.parse(localStorage.getItem(HOME_NEWS_VERSION_PREF));
    if (Array.isArray(saved)) return HOME_NEWS_VERSION_KEYS.filter(key => saved.includes(key));
  } catch (_) { /* 本地存储不可用时仍可筛选。 */ }
  return HOME_NEWS_VERSION_KEYS;
}

function homeNewsVersion(item) {
  return HOME_NEWS_VERSION_KEYS.includes(item.home_news_version) ? item.home_news_version : "other";
}

function matchesHomeNews(item, query) {
  const version = homeNewsVersion(item);
  return PORTAL_STATE.homeNews.versions.includes(version) && (matchItem(item, query, HOME_NEWS_VERSIONS[version])
    || homeNewsSourceName(item).toLowerCase().includes(query));
}

function renderHomeNewsBadge(item) {
  const version = homeNewsVersion(item);
  return renderVersionBadge(version, HOME_NEWS_VERSIONS[version],
    item.source === 'blizzard_tracker' ? item.forum_category?.name : '');
}

function homeNewsKeys() {
  return Object.keys(SECTION_MAP).filter((key) => SECTION_MAP[key].homeNews);
}

function homeNewsToday(now = new Date()) {
  return new Date(now.getTime() + 8 * 3600000).toISOString().slice(0, 10);
}

function homeNewsPresetRange(days, now = new Date()) {
  const end = homeNewsToday(now);
  const start = new Date(`${end}T00:00:00Z`);
  start.setUTCDate(start.getUTCDate() - days + 1);
  return {start_date: start.toISOString().slice(0, 10), end_date: end};
}

const HOME_NEWS_PREF_KEY = "wowdaily:home-news:dates:v1";

function validHomeNewsRange(range, now = new Date()) {
  const validDate = (value) => {
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    const date = new Date(`${value}T00:00:00Z`);
    return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
  };
  return range && validDate(range.start_date) && validDate(range.end_date)
    && range.start_date <= range.end_date && range.end_date <= homeNewsToday(now);
}

function loadHomeNewsPreferences(now = new Date()) {
  try {
    const saved = JSON.parse(localStorage.getItem(HOME_NEWS_PREF_KEY));
    if (saved?.version === 1) {
      if ([1, 3, 7].includes(saved.preset)) {
        return {preset: saved.preset, range: homeNewsPresetRange(saved.preset, now)};
      }
      if (saved.preset === null && validHomeNewsRange(saved.range, now)) {
        return {preset: null, range: {start_date: saved.range.start_date, end_date: saved.range.end_date}};
      }
    }
  } catch (_error) {
    // 本地存储不可用或记录损坏时回退到近3天。
  }
  return {preset: 3, range: homeNewsPresetRange(3, now)};
}

function saveHomeNewsPreferences() {
  const {preset, range} = PORTAL_STATE.homeNews;
  try {
    localStorage.setItem(HOME_NEWS_PREF_KEY, JSON.stringify({version: 1, preset,
      ...(preset === null ? {range} : {})}));
  } catch (_error) {
    // 禁用本地存储时，当前页面仍正常切换日期。
  }
}

function homeNewsRange() {
  if (!PORTAL_STATE.homeNews.range) Object.assign(PORTAL_STATE.homeNews, loadHomeNewsPreferences());
  return PORTAL_STATE.homeNews.range;
}

function homeNewsUrl(key) {
  const base = SECTION_MAP[key].url;
  const range = homeNewsRange();
  return `${base}${base.includes("?") ? "&" : "?"}start_date=${encodeURIComponent(range.start_date)}&end_date=${encodeURIComponent(range.end_date)}`;
}

function homeNewsSourceName(item) {
  return HOME_NEWS_SOURCE_NAMES[item.source] || item.source || "来源未标注";
}

function initHomePtrCountdown() {
  const countdown = document.querySelector("#home-ptr-countdown[data-ptr-countdown-target]");
  if (!countdown) return;
  const target = Date.parse(countdown.dataset.ptrCountdownTarget);
  if (!Number.isFinite(target)) return;
  const timer = countdown.querySelector(".home-ptr-countdown-timer");
  const parts = ["天", "时", "分", "秒"].map(unit => {
    const part = document.createElement("span");
    part.className = "home-ptr-countdown-part";
    const value = document.createElement("strong");
    part.append(value, ` ${unit}`);
    return {part, value};
  });
  let interval;

  function stop() {
    window.clearInterval(interval);
    interval = undefined;
  }

  function render() {
    const remaining = target - Date.now();
    if (remaining <= 0) {
      countdown.dataset.state = "ended";
      timer.textContent = countdown.dataset.ptrCountdownDone || "已开启";
      stop();
      return false;
    }
    if (countdown.dataset.state !== "active") {
      countdown.dataset.state = "active";
      timer.replaceChildren(...parts.map(({part}) => part));
    }
    const seconds = Math.ceil(remaining / 1000);
    const values = [Math.floor(seconds / 86400), Math.floor(seconds / 3600) % 24,
      Math.floor(seconds / 60) % 60, seconds % 60];
    parts.forEach(({value}, index) => {
      value.textContent = String(values[index]).padStart(2, "0");
    });
    return true;
  }

  function start() {
    if (render()) interval = window.setInterval(render, 1000);
  }

  start();
  window.addEventListener("pagehide", stop);
  window.addEventListener("pageshow", event => {
    if (event.persisted) start();
  });
}

function renderHomePtrExtras(payload) {
  const notes = Array.isArray(payload.dev_notes) ? payload.dev_notes.slice(0, 6) : [];
  document.getElementById("home-ptr-devnotes-empty").hidden = notes.length > 0;
  const reportRows = (rows, mining = false) => rows.map(item => {
    const href = sanitizeHref(item.href);
    const title = escapeHtml(item.title || "未提供标题");
    const badge = (item.is_new ?? item.is_today) ? '<span class="home-ptr-new-badge" aria-label="近3天新发布">新！</span>' : "";
    const text = badge + title;
    const progress = mining ? " data-report-loading" : "";
    const link = href ? `<a class="home-ptr-news-title" href="${escapeHtml(href)}"${progress}>${text}</a>`
      : `<span class="home-ptr-news-title">${text}</span>`;
    const labels = (item.labels || []).map(([key, value]) => `<span class="wow-report-label is-${escapeHtml(key)}">${escapeHtml(value)}</span>`).join("");
    const published = String(item.publish_time || "");
    const label = [item.source_label, item.tag, item.build_label].filter(Boolean).join(" · ");
    return `<li><div class="home-ptr-report-heading">${labels}${link}</div><div class="home-ptr-meta"><time datetime="${escapeHtml(published.replace(" ", "T"))}+08:00">${escapeHtml(published.slice(5, 16))}</time><span class="home-ptr-source">${escapeHtml(label)}</span></div></li>`;
  }).join("");
  document.getElementById("home-ptr-devnotes").innerHTML = reportRows(notes);
  if (Array.isArray(payload.reports)) {
    const reportStatus = document.getElementById("home-ptr-reports-status");
    reportStatus.hidden = payload.reports.length > 0;
    reportStatus.textContent = "暂无 PTR 挖掘报告。";
    document.getElementById("home-ptr-reports").innerHTML = reportRows(payload.reports, true);
  }

  const schedule = document.getElementById("home-ptr-schedule");
  const events = Array.isArray(payload.schedule) ? payload.schedule : [];
  schedule.hidden = !events.length;
  if (!events.length) return;
  const live = events.filter(item => item.status === "live").length;
  document.getElementById("home-ptr-schedule-summary").textContent = live
    ? `进行中 ${live} · 近期共 ${events.length} 场` : `近期共 ${events.length} 场`;
  const source = document.getElementById("home-ptr-schedule-source");
  const sourceHref = sanitizeHref(events[0].source_url);
  source.hidden = !sourceHref;
  if (sourceHref) source.href = sourceHref;
  const eventRow = (item, date) => {
    const clock = date && item.time_label?.length <= 5 ? `${item.date_label} ${item.time_label}` : item.time_label;
    const title = [item.difficulty_label, item.title].filter(Boolean).join(" · ");
    const label = [item.date_label, item.time_label, title, item.status_label].filter(Boolean).join(" · ");
    const href = sanitizeHref(item.source_url);
    const content = `<span class="home-ptr-schedule-dot" data-status="${item.status === "live" ? "live" : "upcoming"}" aria-hidden="true"></span><time datetime="${escapeHtml(item.start_at)}">${escapeHtml(clock)}</time><span class="home-ptr-schedule-title">${escapeHtml(title)}</span>`;
    return `<li title="${escapeHtml(label)}">${href ? `<a href="${escapeHtml(href)}" aria-label="${escapeHtml(label)}">${content}</a>` : `<span aria-label="${escapeHtml(label)}">${content}</span>`}</li>`;
  };
  document.getElementById("home-ptr-schedule-preview").innerHTML = events.slice(0, 3).map(item => eventRow(item, true)).join("");
  const more = document.getElementById("home-ptr-schedule-more");
  const toggle = document.getElementById("home-ptr-schedule-toggle");
  const days = new Map();
  for (const item of events.slice(3)) {
    if (!days.has(item.date_label)) days.set(item.date_label, []);
    days.get(item.date_label).push(item);
  }
  more.innerHTML = [...days].map(([day, rows]) =>
    `<h4>${escapeHtml(day)}</h4><ul>${rows.map(item => eventRow(item, false)).join("")}</ul>`).join("");
  toggle.hidden = !days.size;
  const setExpanded = open => {
    more.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.textContent = open ? "收起" : `展开全部 (${events.length})`;
  };
  setExpanded(false);
  toggle.onclick = () => setExpanded(more.hidden);
}

async function loadHomePtrNews() {
  const list = document.getElementById("home-ptr-news");
  const status = document.getElementById("home-ptr-status");
  if (!list || !status) return;
  const reportStatus = document.getElementById("home-ptr-reports-status");
  try {
    const response = await fetch("/portal/api/home/ptr-news/", { credentials: "same-origin" });
    const payload = await response.json();
    renderHomePtrExtras(payload);
    const state = payload?.snapshot?.state;
    if (!response.ok || payload?.status !== "success" || state === "error" || !Array.isArray(payload.data)) {
      throw new Error("新闻暂时无法读取");
    }
    const rows = payload.data.slice(0, 6);
    list.innerHTML = rows.map(item => {
      const published = String(item.publish_time || "");
      const title = escapeHtml(item.title_cn || item.title || "未提供标题");
      // The PTR projection chooses the local reader or the source; an empty href is intentional.
      const href = sanitizeHref(item.href);
      const link = href ? `<a class="home-ptr-news-title" href="${escapeHtml(href)}">${title}</a>`
        : `<span class="home-ptr-news-title">${title}</span>`;
      const time = published ? `<time datetime="${escapeHtml(published.replace(" ", "T"))}+08:00">${escapeHtml(published.slice(0, 16))}</time>` : "";
      const description = item.description ? `<p class="home-ptr-news-desc">${escapeHtml(item.description)}</p>` : "";
      return `<li>${link}<div class="home-ptr-meta">${time}<span class="home-ptr-source">${escapeHtml(homeNewsSourceName(item))}</span></div>${description}</li>`;
    }).join("");
    const autoState = payload.snapshot?.auto_state || state;
    status.textContent = autoState === "pending" ? "自动新闻正在准备中。"
      : autoState === "error" ? "暂时无法读取自动新闻。"
      : autoState === "stale" ? "自动新闻更新延迟，使用上次同步的数据。"
      : rows.length ? "" : "暂无新闻。";
  } catch (_) {
    status.textContent = "暂时无法读取新闻，请稍后刷新。";
    if (reportStatus.textContent === "正在加载挖掘报告…") {
      reportStatus.textContent = "暂时无法读取挖掘报告。";
      const retry = document.createElement("button");
      retry.type = "button";
      retry.textContent = "重试";
      retry.onclick = () => {
        reportStatus.textContent = "正在加载挖掘报告…";
        loadHomePtrNews();
      };
      reportStatus.append(retry);
    }
  }
}

function renderHomeNews(key) {
  const list = document.getElementById(SECTION_MAP[key].listId);
  if (!list) return;
  const news = PORTAL_STATE.homeNews;
  const setVisible = (visible) => {
    for (const id of [`news-source-${key}`, `news-jump-${key}`]) {
      const element = document.getElementById(id);
      if (element) element.hidden = !visible;
    }
    const empty = document.getElementById("home-news-empty");
    if (empty) {
      let message = "";
      if (!news.versions.length) message = "请至少选择一个新闻版本以查看资讯。";
      else if (homeNewsKeys().every(k => news.status[k] === "ready" && document.getElementById(`news-source-${k}`)?.hidden)) {
        message = getSearchQuery() || news.versions.length < HOME_NEWS_VERSION_KEYS.length
          ? "未找到符合筛选条件的新闻，请调整版本、日期或搜索词。" : "所选日期暂无新闻。";
      }
      if (empty.textContent !== message) empty.textContent = message;
    }
  };
  const state = news.status[key] || "loading";
  const count = document.getElementById(`news-count-${key}`);
  list.setAttribute?.("aria-busy", String(state === "loading"));
  if (!news.versions.length) {
    list.innerHTML = "";
    if (count) count.textContent = "0 条";
    setVisible(false);
    return;
  }
  if (state === "loading") {
    setVisible(true);
    if (count) count.textContent = "正在读取";
    list.innerHTML = '<p class="home-news-message">正在读取所选日期的新闻…</p>';
    return;
  }
  if (state === "error" || state === "pending") {
    setVisible(true);
    if (count) count.textContent = state === "pending" ? "数据准备中" : "暂未读取";
    const message = state === "pending" ? "新闻数据正在准备，请稍后重试。" : "该来源暂时无法读取，请重试。";
    list.innerHTML = `<p class="home-news-message" role="status">${message}<button type="button" data-home-news-retry="${escapeHtml(key)}">重试</button></p>`;
    return;
  }
  const allItems = PORTAL_STATE.dataBySection[key] || [];
  const query = getSearchQuery();
  const items = allItems.filter(item => matchesHomeNews(item, query))
    .sort((a, b) => String(b.publish_time || "").localeCompare(String(a.publish_time || "")) || Number(b.id || 0) - Number(a.id || 0));
  if (count) count.textContent = query || news.versions.length < HOME_NEWS_VERSION_KEYS.length ? `匹配 ${items.length} / ${allItems.length} 条` : `所选日期 · ${allItems.length} 条`;
  const snapshot = news.snapshots[key];
  const notice = snapshot?.state === "stale"
    ? `<p class="home-news-notice" role="status">${escapeHtml(snapshot.message || "新闻更新暂未完成，正在展示上次数据。")}</p>` : "";
  if (!items.length) {
    list.innerHTML = "";
    setVisible(false);
    return;
  }
  setVisible(true);
  // 每个来源按发布时间连续排列，日期仅用于范围筛选，不拆成每日分组。
  const entries = items.map((item) => {
      const title = escapeHtml(item.title_cn || item.title || "未提供标题");
      const original = sanitizeHref(item.url || "");
      const internal = (key === "blueposts" || key === "wowhead" || key === "icy_veins") && /^\d+$/.test(String(item.id))
        ? `/portal/article/${item.id}/` : "";
      const href = internal || original;
      const link = href ? `<a class="home-news-title" href="${escapeHtml(href)}"${internal ? "" : ' target="_blank" rel="noreferrer"'}>${title}</a>`
        : `<span class="home-news-title">${title}</span>`;
      const author = item.author && item.author !== item.source && item.author !== homeNewsSourceName(item)
        ? `<span>${escapeHtml(item.author)}</span>` : "";
      const versionBadge = renderHomeNewsBadge(item);
      const published = String(item.publish_time || "");
      return `<li class="home-news-row">
        <div>${link}<div class="home-news-meta"><span class="home-news-origin">${escapeHtml(homeNewsSourceName(item))}</span>${versionBadge}${author}
          <time class="home-news-time" datetime="${escapeHtml(published.replace(" ", "T"))}+08:00">${escapeHtml(published.slice(0, 16))}</time>
        </div></div>
      </li>`;
  }).join("");
  list.innerHTML = `${notice}<ul class="home-news-items">${entries}</ul>`;
}

function renderHomeNewsControls() {
  const controls = document.getElementById("home-news-controls");
  if (!controls) return;
  const news = PORTAL_STATE.homeNews;
  const range = homeNewsRange();
  controls.querySelectorAll("[data-news-days]").forEach((button) => {
    button.setAttribute("aria-pressed", String(Number(button.dataset.newsDays) === news.preset));
  });
  document.getElementById("home-news-custom-toggle").setAttribute("aria-pressed", String(news.preset === null));
  document.getElementById("home-news-range").textContent = `${range.start_date} 至 ${range.end_date} · 北京时间 · 按发布时间`;
  for (const [id, value] of [["home-news-start", range.start_date], ["home-news-end", range.end_date]]) {
    const input = document.getElementById(id);
    input.max = homeNewsToday();
    input.value = value;
  }
}

async function reloadHomeNews() {
  const keys = homeNewsKeys();
  // 先使所有旧请求失效，再启动有界并发，防止旧日期内容混入新范围。
  for (const key of keys) {
    PORTAL_STATE.sectionRequests[key] = (PORTAL_STATE.sectionRequests[key] || 0) + 1;
    PORTAL_STATE.dataBySection[key] = [];
    PORTAL_STATE.homeNews.status[key] = "loading";
    renderHomeNews(key);
  }
  renderTodayStrip();
  updateSearchMeta();
  await loadHomepageSections(keys);
}

function bindHomeNewsControls() {
  const controls = document.getElementById("home-news-controls");
  if (!controls || PORTAL_STATE.homeNews.bound) return;
  const custom = document.getElementById("home-news-custom");
  const toggle = document.getElementById("home-news-custom-toggle");
  const error = document.getElementById("home-news-date-error");
  const versions = controls.querySelectorAll('input[name="home-news-version"]');
  versions.forEach(input => {
    input.checked = PORTAL_STATE.homeNews.versions.includes(input.value);
    input.addEventListener("change", () => {
      const selected = Array.from(versions).filter(box => box.checked).map(box => box.value);
      PORTAL_STATE.homeNews.versions = selected;
      try { localStorage.setItem(HOME_NEWS_VERSION_PREF, JSON.stringify(selected)); } catch (_) { /* 仅保留本页状态。 */ }
      homeNewsKeys().forEach(renderHomeNews);
      renderTodayStrip();
      updateSearchMeta();
    });
  });
  controls.querySelectorAll(".home-news-jumps a").forEach((link) => {
    link.addEventListener("click", (event) => {
      const section = document.getElementById(link.hash.slice(1));
      if (!section) return;
      event.preventDefault();
      window.history.replaceState(null, "", link.hash);
      scrollToPortalSection(section);
    });
  });
  controls.querySelectorAll("[data-news-days]").forEach((button) => {
    button.addEventListener("click", () => {
      const days = Number(button.dataset.newsDays);
      PORTAL_STATE.homeNews.preset = days;
      PORTAL_STATE.homeNews.range = homeNewsPresetRange(days);
      saveHomeNewsPreferences();
      custom.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      error.hidden = true;
      renderHomeNewsControls();
      reloadHomeNews();
    });
  });
  toggle.addEventListener("click", () => {
    custom.hidden = !custom.hidden;
    toggle.setAttribute("aria-expanded", String(!custom.hidden));
    if (!custom.hidden) document.getElementById("home-news-start").focus();
  });
  custom.addEventListener("submit", (event) => {
    event.preventDefault();
    const start = document.getElementById("home-news-start").value;
    const end = document.getElementById("home-news-end").value;
    if (!validHomeNewsRange({start_date: start, end_date: end})) {
      error.textContent = "请选择有效日期：开始日期不能晚于结束日期，结束日期不能晚于今天。";
      error.hidden = false;
      return;
    }
    error.hidden = true;
    PORTAL_STATE.homeNews.preset = null;
    PORTAL_STATE.homeNews.range = {start_date: start, end_date: end};
    saveHomeNewsPreferences();
    renderHomeNewsControls();
    reloadHomeNews();
  });
  document.getElementById("home-news-sources").addEventListener("click", (event) => {
    const button = event.target.closest("[data-home-news-retry]");
    if (button && SECTION_MAP[button.dataset.homeNewsRetry]?.homeNews) loadSection(button.dataset.homeNewsRetry);
  });
  PORTAL_STATE.homeNews.bound = true;
  renderHomeNewsControls();
  if (!PORTAL_STATE.homeNews.versions.length) homeNewsKeys().forEach(renderHomeNews);
}

function classColor(slug) {
  const m = {
    "death-knight": "#C41F3B",
    "demon-hunter": "#A330C9",
    "druid": "#FF7D0A",
    "evoker": "#33937F",
    "hunter": "#ABD473",
    "mage": "#69CCF0",
    "monk": "#00FF96",
    "paladin": "#F58CBA",
    "priest": "#E5E7EB",
    "rogue": "#FFF569",
    "shaman": "#0070DE",
    "warlock": "#9482C9",
    "warrior": "#C79C6E",
  };
  return m[String(slug || "").toLowerCase()] || "#94a3b8";
}

function renderMplusControls(dungeons) {
  const el = document.getElementById("mplus-controls");
  if (!el) return;
  const list = Array.isArray(dungeons) ? dungeons : [];

  const active = PORTAL_STATE.activeDungeon || "";
  const options =
    `<option value="">全部副本</option>` +
    list.map((d) => `<option value="${escapeHtml(d.slug)}">${escapeHtml(d.name_cn || d.slug)}</option>`).join("");
  el.innerHTML = `<div class="flex items-center gap-2">
    <div class="text-xs text-slate-600">副本</div>
    <select id="mplus-dungeon-select" class="text-sm rounded-xl border border-slate-200 bg-white/80 px-3 py-1.5 focus:outline-none focus:ring-2 focus:ring-indigo-400">
      ${options}
    </select>
  </div>`;
  const sel = document.getElementById("mplus-dungeon-select");
  if (sel) {
    sel.value = active;
    sel.addEventListener("change", () => {
      PORTAL_STATE.activeDungeon = sel.value || "";
      renderMplusSelection();
      updateSearchMeta();
    });
  }
}

function renderRankingSnapshotStatus(containerId, payload) {
  const el = document.getElementById(containerId);
  if (!el || !payload?.snapshot || payload.snapshot.state === "ready") return;
  const note = document.createElement("div");
  note.className = "text-sm text-slate-500 mb-2";
  note.textContent = payload.snapshot.message || "数据尚未准备好，请稍后查看。";
  if (payload.snapshot.state === "pending") el.replaceChildren(note);
  else el.prepend(note);
}

function renderMplusSelection() {
  const payload = PORTAL_STATE.mplusRankingsPayload || {};
  const items = PORTAL_STATE.activeDungeon
    ? (payload.runs_by_dungeon?.[PORTAL_STATE.activeDungeon] || []) : (payload.items || []);
  PORTAL_STATE.dataBySection.mplus_rankings = items;
  renderMplusRuns(SECTION_MAP.mplus_rankings.listId, items);
  renderRankingSnapshotStatus(SECTION_MAP.mplus_rankings.listId, payload);
}

function renderMplusCutoffs(containerId, payload) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const rawItems = payload?.items;
  const items = Array.isArray(rawItems) ? rawItems : [];
  const query = getSearchQuery();
  const filtered = filterItems(items, query);
  if (!items.length) {
    el.innerHTML = `<div class="text-slate-500">暂无数据</div>`;
    return;
  }
  if (!filtered.length) {
    el.innerHTML = `<div class="text-slate-500">无匹配结果</div>`;
    return;
  }

  const season = escapeHtml(payload?.season || "");
  const updatedAt = escapeHtml(payload?.updated_at || "");
  const metaParts = [];
  if (season) metaParts.push(`<span>赛季：${season}</span>`);
  if (updatedAt) metaParts.push(`<span>更新：${updatedAt}</span>`);
  const meta = metaParts.length ? `<div class="text-xs text-slate-500 mb-2 flex flex-wrap gap-x-3 gap-y-1">${metaParts.join("")}</div>` : "";

  const fmt = (v) => {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(2) : "--";
  };

  const fmtDiff = (cur, prev) => {
    const c = Number(cur);
    const p = Number(prev);
    if (!Number.isFinite(c) || !Number.isFinite(p)) return { text: "--", cls: "text-slate-400" };
    const d = c - p;
    if (Math.abs(d) < 0.005) return { text: "0.00", cls: "text-slate-400" };
    const sign = d > 0 ? "+" : "";
    const cls = d > 0 ? "text-emerald-600" : "text-red-500";
    return { text: `${sign}${d.toFixed(2)}`, cls };
  };

  const rows = filtered
    .slice(0, 6)
    .map((it) => {
      const region = escapeHtml(it.region_name || it.region || "");
      const href = sanitizeHref(it.source_url || it.url || "");
      const url = escapeHtml(href);
      const rCell = url
        ? `<a class="font-medium text-slate-900 hover:text-indigo-700" href="${url}" target="_blank" rel="noreferrer">${region}</a>`
        : `<span class="font-medium text-slate-900">${region}</span>`;
      const diff01 = fmtDiff(it.cutoff_0_1, it.cutoff_0_1_prev);
      const diff1 = fmtDiff(it.cutoff_1, it.cutoff_1_prev);
      return `<tr class="border-t border-slate-100">
        <td class="px-3 py-2">${rCell}</td>
        <td class="px-3 py-2 text-right tabular-nums">${escapeHtml(fmt(it.cutoff_0_1))}</td>
        <td class="px-3 py-2 text-right tabular-nums text-xs ${diff01.cls}">${escapeHtml(diff01.text)}</td>
        <td class="px-3 py-2 text-right tabular-nums">${escapeHtml(fmt(it.cutoff_1))}</td>
        <td class="px-3 py-2 text-right tabular-nums text-xs ${diff1.cls}">${escapeHtml(diff1.text)}</td>
      </tr>`;
    })
    .join("");

  el.innerHTML = `${meta}<div class="rounded-xl border border-slate-200 bg-white overflow-hidden">
    <table class="w-full text-sm">
      <thead class="bg-slate-50">
        <tr>
          <th class="px-3 py-2 text-left font-semibold text-slate-700">服务器</th>
          <th class="px-3 py-2 text-right font-semibold text-slate-700">0.1%</th>
          <th class="px-3 py-2 text-right font-semibold text-slate-700">较前</th>
          <th class="px-3 py-2 text-right font-semibold text-slate-700">1%</th>
          <th class="px-3 py-2 text-right font-semibold text-slate-700">较前</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>
  </div>`;
}

const PEAK_CLASS_CN = {
  "death-knight": "死亡骑士",
  "demon-hunter": "恶魔猎手",
  "druid": "德鲁伊",
  "evoker": "唤魔师",
  "hunter": "猎人",
  "mage": "法师",
  "monk": "武僧",
  "paladin": "圣骑士",
  "priest": "牧师",
  "rogue": "潜行者",
  "shaman": "萨满祭司",
  "warlock": "术士",
  "warrior": "战士",
};

const PEAK_SPEC_CN = {
  "blood": "鲜血",
  "frost": "冰霜",
  "unholy": "邪恶",
  "havoc": "浩劫",
  "vengeance": "复仇",
  "devourer": "噬灭",
  "balance": "平衡",
  "feral": "野性",
  "guardian": "守护",
  "restoration": "恢复",
  "devastation": "湮灭",
  "preservation": "恩护",
  "augmentation": "增辉",
  "beast-mastery": "兽王",
  "marksmanship": "射击",
  "survival": "生存",
  "arcane": "奥术",
  "fire": "火焰",
  "brewmaster": "酒仙",
  "mistweaver": "织雾",
  "windwalker": "踏风",
  "holy": "神圣",
  "protection": "防护",
  "retribution": "惩戒",
  "discipline": "戒律",
  "shadow": "暗影",
  "assassination": "奇袭",
  "outlaw": "狂徒",
  "subtlety": "敏锐",
  "elemental": "元素",
  "enhancement": "增强",
  "affliction": "痛苦",
  "demonology": "恶魔学识",
  "destruction": "毁灭",
  "arms": "武器",
  "fury": "狂怒",
};

const PEAK_CLASS_SPEC_CN = {
  "druid:restoration": "奶德",
  "shaman:restoration": "奶萨",
  "druid:guardian": "熊德",
  "paladin:holy": "神圣",
  "priest:holy": "神圣",
};

function peakCnClass(slug, fallback) {
  const k = String(slug || "").toLowerCase();
  return PEAK_CLASS_CN[k] || fallback || slug || "";
}

function peakCnSpec(slug, fallback) {
  const k = String(slug || "").toLowerCase();
  return PEAK_SPEC_CN[k] || fallback || slug || "";
}

function peakCnClassSpec(classSlug, specSlug, fallback) {
  const cls = String(classSlug || "").toLowerCase();
  const spec = String(specSlug || "").toLowerCase();
  return PEAK_CLASS_SPEC_CN[`${cls}:${spec}`] || peakCnSpec(specSlug, fallback);
}

function renderPeakSpecControls(payload) {
  const el = document.getElementById("peak-spec-controls");
  if (!el) return;
  const season = payload?.season ? escapeHtml(payload.season) : "";
  el.innerHTML = season ? `<div class="text-xs text-slate-500">赛季：${season}</div>` : "";
}

function peakPlayerRankingUrl(spec) {
  const direct = sanitizeHref(spec?.player_ranking_url || "");
  if (/^\/portal\/spec\/[A-Za-z]+\/[A-Za-z]+\/$/.test(direct)) return direct;
  const legacy = /^\/portal\/spec\/([A-Za-z]+)\/([A-Za-z]+)\/dungeons\/?$/.exec(spec?.aggregate_url || "");
  if (legacy) return `/portal/spec/${legacy[1]}/${legacy[2]}/`;
  const { class_name: cls, spec_name: name } = spec || {};
  return [cls, name].every(value => typeof value === "string" && /^[A-Za-z]+$/.test(value))
    ? `/portal/spec/${cls}/${name}/` : "";
}

function renderPeakSpecGrid(containerId, payload) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const items = Array.isArray(payload?.items) ? payload.items : [];
  if (!items.length) {
    el.innerHTML = `<div class="text-slate-500">暂无数据</div>`;
    return;
  }

  const q = String(getSearchQuery() || "").trim().toLowerCase();
  const beforeCards = [];
  const druidCards = [];
  const afterCards = [];
  let sawDruid = false;
  for (const spec of items) {
    const classSlug = spec?.class_slug || "";
    const className = spec?.class_name || classSlug;
    const specName = spec?.spec_name || spec?.spec_slug || "";
    const specSlug = spec?.spec_slug || "";
    const top = Array.isArray(spec?.items) ? spec.items : [];

    const titleColor = classColor(classSlug);
    const softBg = portalHexToRgba(titleColor, 0.1);
    const title = `${peakCnClass(classSlug, className)} · ${peakCnClassSpec(classSlug, specSlug, specName)}`;
    const titleLower = String(title).toLowerCase();

    let filtered = top;
    if (q) {
      const matchTitle = titleLower.includes(q);
      filtered = matchTitle ? top : top.filter((x) => String(x?.name || "").toLowerCase().includes(q));
      if (!filtered.length) continue;
    }

    const rankingUrl = peakPlayerRankingUrl(spec);
    const rankingLabel = escapeHtml(`查看${title} Top 20 人物榜`);
    const heading = rankingUrl
      ? `<a class="portal-peak-ranking text-slate-900" href="${escapeHtml(rankingUrl)}" title="${rankingLabel}" aria-label="${rankingLabel}">${escapeHtml(title)}</a>`
      : escapeHtml(title);
    const top3 = filtered.slice(0, 3);
    const rows = top3.map((x) => {
      const name = escapeHtml(x?.name || "-");
      const score = x?.score != null ? escapeHtml(Number(x.score).toFixed(1)) : "-";
      const realm = String(x?.realm_name || "").trim();
      const region = String(x?.rio_region_slug || "").trim().toUpperCase();
      const server = escapeHtml([realm, region].filter(Boolean).join(" "));
      const dotBorder = classSlug === "priest" ? "border-slate-400" : "border-slate-200";
      const dot = `<span class="inline-block w-2 h-2 rounded-full border ${dotBorder}" style="background:${titleColor}"></span>`;
      const characterHref = sanitizeHref(x?.character_url || "");
      const linkText = characterHref
        ? `<a class="text-slate-900 hover:underline font-semibold" href="${escapeHtml(characterHref)}">${name}</a>`
        : `<span class="text-slate-900 font-semibold">${name}</span>`;
      const link = `<span class="inline-flex items-center gap-1.5">${dot}${linkText}</span>`;
      const left = server ? `<div class="text-xs text-slate-900 truncate">${link} <span class="text-slate-300">·</span> <span class="text-slate-500 font-medium">${server}</span></div>` : `<div class="text-xs text-slate-900 truncate">${link}</div>`;
      return `<div class="flex items-center justify-between gap-2 py-0.5">
        <div class="min-w-0">
          ${left}
        </div>
        <div class="text-xs text-slate-700 font-semibold tabular-nums">${score}</div>
      </div>`;
    });

    const cardHtml = `<div class="portal-peak-card relative overflow-hidden rounded-xl border border-slate-200 bg-white/70 px-3 py-2">
      <div class="absolute inset-0 pointer-events-none" style="background:linear-gradient(90deg, ${softBg} 0%, transparent 62%);"></div>
      <div class="absolute left-0 top-0 bottom-0 w-1" style="background:${titleColor}"></div>
      <div class="relative">
        <div class="flex items-center gap-2 pb-2 border-b border-slate-100">
          <div class="min-w-0">
            <div class="text-xs font-semibold text-slate-900 truncate">${heading}</div>
          </div>
        </div>
        <div class="pt-1">${rows.join("")}</div>
      </div>
    </div>`;

    if (classSlug === "druid") {
      sawDruid = true;
      druidCards.push(cardHtml);
    } else if (!sawDruid) {
      beforeCards.push(cardHtml);
    } else {
      afterCards.push(cardHtml);
    }
  }

  const sections = [];
  const grid3 = (arr) => `<div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">${arr.join("")}</div>`;
  const grid4 = (arr) => `<div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">${arr.join("")}</div>`;
  if (beforeCards.length) sections.push(grid3(beforeCards));
  if (druidCards.length) sections.push(grid4(druidCards));
  if (afterCards.length) sections.push(grid3(afterCards));

  if (!sections.length) {
    el.innerHTML = `<div class="text-slate-500">无匹配结果</div>`;
    return;
  }

  el.innerHTML = `<div class="space-y-3">${sections.join("")}</div>`;
}

function renderMplusRuns(containerId, items) {
  const el = document.getElementById(containerId);
  if (!el) return;
  if (!items || !items.length) {
    el.innerHTML = `<div class="text-slate-500">暂无数据</div>`;
    return;
  }
  const q = getSearchQuery();
  const filtered = filterItems(items, q);
  if (!filtered.length) {
    el.innerHTML = `<div class="text-slate-500">无匹配结果</div>`;
    return;
  }

  const fmtTime = (sec) => {
    if (!sec && sec !== 0) return "--";
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  };

  const renderMember = (m) => {
    const name = escapeHtml(m?.name || "-");
    const color = classColor(m?.class_slug);
    const border = m?.class_slug === "priest" ? "border-slate-400" : "border-transparent";
    const iconUrl = sanitizeHref(m?.spec_icon_url);
    const specLabel = escapeHtml([m?.class_name_cn || m?.class, m?.spec_name_cn || m?.spec].filter(Boolean).join(" · ") || "专精未知");
    const icon = iconUrl
      ? `<img class="portal-mplus-spec-icon h-5 w-5 shrink-0 rounded border object-cover" src="${escapeHtml(portalImageUrl(iconUrl))}" width="20" height="20" alt="${specLabel}" title="${specLabel}" style="border-color:${color}" loading="lazy" decoding="async">`
      : `<span class="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded border border-slate-300 text-xs text-slate-500" title="专精未知" aria-label="专精未知">?</span>`;
    const characterHref = sanitizeHref(m?.character_url || "");
    const tag = characterHref ? "a" : "span";
    const href = characterHref ? ` href="${escapeHtml(characterHref)}"` : "";
    return `<${tag}${href} class="portal-mplus-member inline-flex items-center gap-1 rounded-md bg-white/70 border ${border} px-1.5 py-0.5">
      ${icon}
      <span class="text-slate-800 text-xs font-medium">${name}</span>
    </${tag}>`;
  };

  const rows = filtered.map((it) => {
    const dungeon = escapeHtml(it.dungeon_cn || it.dungeon || "");
    const level = it.level || 0;
    const time = fmtTime(it.time_seconds);
    const score = it.score ? Number(it.score).toFixed(1) : "--";
    const party = Array.isArray(it.party) ? it.party : [];
    const tank = party.find((p) => (p.role || "") === "tank") || {};
    const healer = party.find((p) => (p.role || "") === "healer") || {};
    const dpsList = party.filter((p) => (p.role || "") === "dps");
    const tankHtml = renderMember(tank);
    const healerHtml = renderMember(healer);
    const dpsHtml = dpsList.length
      ? dpsList.map(renderMember).join("")
      : (Array.isArray(it.dps) ? it.dps.map((x) => `<span class="text-xs text-slate-600">${escapeHtml(x)}</span>`).join(" / ") : "-");
    let runHref = sanitizeHref(it.run_url);
    const runRef = runHref.match(/^https?:\/\/(?:www\.)?(?:raider\.io|raiderio\.com)\/(?:[a-z]{2}\/)?mythic-plus-runs\/(?:(season-[a-z0-9-]+)\/)?([1-9][0-9]*)(?:-[a-zA-Z0-9-]+)?\/?(?:[?#].*)?$/);
    const season = runRef?.[1] || it.season;
    let fallbackDetail = "";
    if (runRef && /^season-[a-z0-9-]+$/.test(season)) {
      fallbackDetail = `/portal/mplus/runs/${season}/${runRef[2]}/`;
      if (!runRef[1]) runHref = `https://raider.io/mythic-plus-runs/${season}/${runRef[2]}`;
    }
    const detailHref = sanitizeHref(it.detail_url) || fallbackDetail;
    const dungeonCell = detailHref
      ? `<a class="font-medium text-slate-900 hover:text-indigo-600" href="${escapeHtml(detailHref)}">${dungeon}</a>`
      : `<div class="font-medium text-slate-900">${dungeon}</div>`;
    const detailLink = detailHref
      ? `<a class="rounded-md bg-indigo-50 px-2 py-1 text-xs font-semibold text-indigo-700 hover:bg-indigo-100" href="${escapeHtml(detailHref)}">详情看板</a>`
      : "";
    const ioLink = runHref
      ? `<a class="text-xs font-medium text-slate-600 hover:text-indigo-700" href="${escapeHtml(runHref)}" target="_blank" rel="noopener noreferrer">IO ↗</a>`
      : "";

    return `<tr class="border-t border-slate-100 hover:bg-slate-50/50">
      <td class="px-3 py-2.5">
        ${dungeonCell}
      </td>
      <td class="px-3 py-2.5 text-center">
        <span class="inline-flex items-center justify-center px-2 py-0.5 rounded-md bg-indigo-50 text-indigo-700 font-semibold text-sm">+${level}</span>
      </td>
      <td class="px-3 py-2.5 text-center tabular-nums text-slate-700">${time}</td>
      <td class="px-3 py-2.5 text-center tabular-nums text-slate-700">${score}</td>
      <td class="px-3 py-2.5">
        <div class="flex flex-wrap items-center gap-1">
          <span class="text-slate-400 text-xs">T</span>${tankHtml}
          <span class="text-slate-400 text-xs ml-1">N</span>${healerHtml}
          <span class="text-slate-400 text-xs ml-1">D</span>${dpsHtml}
        </div>
      </td>
      <td class="px-3 py-2.5">
        <div class="flex items-center justify-end gap-2 whitespace-nowrap">${detailLink}${ioLink}</div>
      </td>
    </tr>`;
  });

  el.innerHTML = `
    <div class="rounded-xl border border-slate-200 bg-white overflow-x-auto">
      <table class="w-full text-sm">
        <thead class="bg-slate-50">
          <tr>
            <th class="px-3 py-2 text-left font-semibold text-slate-700">副本</th>
            <th class="px-3 py-2 text-center font-semibold text-slate-700">层数</th>
            <th class="px-3 py-2 text-center font-semibold text-slate-700">时间</th>
            <th class="px-3 py-2 text-center font-semibold text-slate-700">分数</th>
            <th class="px-3 py-2 text-left font-semibold text-slate-700">队伍配置</th>
            <th class="px-3 py-2 text-right font-semibold text-slate-700">链接</th>
          </tr>
        </thead>
        <tbody>${rows.join("")}</tbody>
      </table>
    </div>
  `;
  el.querySelectorAll('.portal-mplus-spec-icon').forEach((image) => {
    image.addEventListener('error', () => {
      image.hidden = true;
    }, {once: true});
  });
}

function portalHexToRgba(hex, alpha) {
  const h = String(hex || "").replace("#", "").trim();
  if (h.length !== 6) return `rgba(0,0,0,${alpha})`;
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

function prepareVideoCover(url) {
  if (!url) return Promise.resolve(null);
  const image = new Image();
  image.className = "portal-video-hero-img";
  image.alt = "";
  image.src = url;
  // 网络长时间无响应时，允许当前项降级后继续轮播。
  return new Promise((resolve) => {
    const timeout = window.setTimeout(() => resolve(null), 15000);
    image.decode().then(() => resolve(image), () => resolve(null))
      .finally(() => window.clearTimeout(timeout));
  });
}

function getFilteredVideos() {
  const items = PORTAL_STATE.dataBySection.videos || [];
  const active = PORTAL_STATE.activeVideoTag || "";
  const q = getSearchQuery();
  const filteredByTag = active ? items.filter((x) => (x.tag || "") === active) : items;
  return filterItems(filteredByTag, q).slice(0, 24);
}

function renderVideoHero(container, videos, index, image) {
  const it = videos[index];
  const title = escapeHtml(it.title || "");
  const urlHref = sanitizeHref(it.url || "");
  const url = escapeHtml(urlHref);
  const author = escapeHtml(it.author || "未知 UP");
  const authorHref = sanitizeHref(it.author_url || "");
  const authorUrl = escapeHtml(authorHref);
  const time = escapeHtml((it.published_at || "").replaceAll("\n", " ").trim());
  const tag = escapeHtml(it.tag || "");
  const source = escapeHtml(it.source || "Bilibili");
  const progress = videos.length > 1 ? `${index + 1} / ${videos.length}` : "";
  const authorHtml = authorUrl
    ? `<a class="portal-video-hero-author" href="${escapeHtml(authorHref)}" target="_blank" rel="noreferrer">${author}</a>`
    : `<span class="portal-video-hero-author">${author}</span>`;
  const titleHtml = url
    ? `<a class="portal-video-hero-title" href="${url}" target="_blank" rel="noreferrer">${title}</a>`
    : `<span class="portal-video-hero-title">${title}</span>`;
  const playHtml = url
    ? `<a class="portal-video-play" href="${url}" target="_blank" rel="noreferrer" aria-label="打开视频">▶</a>`
    : `<span class="portal-video-play" aria-hidden="true">▶</span>`;
  container.innerHTML = `
    <div class="portal-video-hero-frame">
      <div class="portal-video-hero-shade"></div>
      <div class="portal-video-hero-top">
        ${tag ? `<span class="portal-video-chip">${tag}</span>` : ""}
        <span class="portal-video-chip portal-video-chip-dark">${source}</span>
        ${progress ? `<span class="portal-video-counter">${progress}</span>` : ""}
      </div>
      ${playHtml}
      <div class="portal-video-hero-body">
        ${titleHtml}
        <div class="portal-video-hero-meta">
          ${svgIcon("icon-user", "w-3.5 h-3.5")}
          ${authorHtml}
          ${time ? `<span class="portal-video-dot"></span><span>${time}</span>` : ""}
        </div>
      </div>
    </div>`;
  if (image) container.firstElementChild.prepend(image);
}

function bindVideoShowcase(root, videos) {
  const hero = root.querySelector("[data-video-hero]");
  const rows = root.querySelectorAll("[data-video-index]");
  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let current = -1;
  let pending = null;
  let nextCover;
  let timer;
  let near = false;
  let hovered = root.matches(":hover");

  const coverFor = (index) => {
    const url = rows[index].querySelector("img")?.dataset.src;
    if (!nextCover || nextCover.url !== url) {
      nextCover = { url, ready: prepareVideoCover(url) };
    }
    return nextCover.ready;
  };
  const schedule = () => {
    window.clearTimeout(timer);
    if (pending?.auto) pending = null;
    if (pending || !near || hovered || motion.matches || videos.length < 2) return;
    const next = (current + 1) % videos.length;
    coverFor(next);
    timer = window.setTimeout(() => select(next, true), 4000);
  };
  async function select(index, auto = false) {
    window.clearTimeout(timer);
    const request = { auto };
    pending = request;
    if (index !== current) {
      const initial = !hero.firstElementChild;
      if (initial) {
        renderVideoHero(hero, videos, index, null);
        rows[index].classList.add("is-active");
      }
      const image = await coverFor(index);
      if (pending !== request) return;
      current = index;
      PORTAL_STATE.activeVideoIndex = index;
      if (initial) {
        if (image) hero.firstElementChild.prepend(image);
      } else {
        renderVideoHero(hero, videos, index, image);
        rows.forEach((row, i) => row.classList.toggle("is-active", i === index));
      }
    }
    pending = null;
    schedule();
  }

  // 原生懒加载在队列滚动容器里可能一次请求整列，只显示进入视口的缩略图。
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.target === root) {
        near = entry.isIntersecting;
        schedule();
      } else if (entry.isIntersecting) {
        const image = entry.target;
        observer.unobserve(image);
        image.onerror = () => {
          image.hidden = true;
          delete image.dataset.src;
        };
        image.src = image.dataset.src;
      }
    }
  }, { rootMargin: "80px 0px" });
  rows.forEach((row, index) => {
    row.addEventListener("click", () => select(index));
    const image = row.querySelector("img");
    if (image) observer.observe(image);
  });
  root.addEventListener("mouseenter", () => { hovered = true; schedule(); });
  root.addEventListener("mouseleave", () => { hovered = false; schedule(); });
  motion.addEventListener("change", schedule);
  observer.observe(root);
  PORTAL_STATE.disposeVideoShowcase = () => {
    pending = null;
    window.clearTimeout(timer);
    observer.disconnect();
    motion.removeEventListener("change", schedule);
  };
  select(PORTAL_STATE.activeVideoIndex);
}

function renderVideos(payload) {
  const tagsEl = document.getElementById(SECTION_MAP.videos.tagsId);
  const listEl = document.getElementById(SECTION_MAP.videos.listId);
  if (!listEl) return;
  PORTAL_STATE.disposeVideoShowcase?.();
  PORTAL_STATE.disposeVideoShowcase = null;
  const tags = payload?.tags || [];
  const items = payload?.items || [];
  PORTAL_STATE.dataBySection.videos = items;
  PORTAL_STATE.videoTags = tags;

  const active = PORTAL_STATE.activeVideoTag || "";
  if (!items || !items.length) {
    if (tagsEl) tagsEl.innerHTML = "";
    listEl.innerHTML = `<div class="rounded-2xl border border-dashed border-slate-200 bg-slate-50/70 p-5 text-sm text-slate-500">暂无近 3 天视频更新</div>`;
    return;
  }
  if (tagsEl) {
    const allBtn = `<button data-video-tag="" class="px-3 py-1 rounded-full text-xs border ${active ? "border-slate-200 bg-white text-slate-700" : "border-fuchsia-700 bg-fuchsia-700 text-white"}">全部</button>`;
    const btns = tags
      .map((t) => {
        const on = active === t;
        return `<button data-video-tag="${escapeHtml(t)}" class="px-3 py-1 rounded-full text-xs border ${on ? "border-fuchsia-700 bg-fuchsia-700 text-white" : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"}">${escapeHtml(t)}</button>`;
      })
      .join("");
    tagsEl.innerHTML = allBtn + btns;
    tagsEl.querySelectorAll("[data-video-tag]").forEach((b) => {
      b.addEventListener("click", () => {
        const tag = b.getAttribute("data-video-tag") || "";
        PORTAL_STATE.activeVideoTag = tag;
        PORTAL_STATE.activeVideoIndex = 0;
        renderVideos(payload);
      });
    });
  }

  const filtered = getFilteredVideos();
  PORTAL_STATE.activeVideoIndex = Math.min(PORTAL_STATE.activeVideoIndex || 0, Math.max(filtered.length - 1, 0));
  if (!filtered.length) {
    listEl.innerHTML = `<div class="rounded-2xl border border-dashed border-slate-200 bg-slate-50/70 p-5 text-sm text-slate-500">无匹配视频</div>`;
    return;
  }
  const previous = listEl.querySelector(".portal-video-hero-frame");
  listEl.innerHTML = `
    <div class="portal-video-showcase">
      <div class="portal-video-hero" data-video-hero></div>
      <div class="portal-video-side">
        <div class="portal-video-side-head">
          <div>
            <div class="text-xs font-semibold text-slate-500">攻略播放队列</div>
            <div class="text-[11px] text-slate-400">自动滚动 · 点击切换大屏</div>
          </div>
          <span class="rounded-full bg-fuchsia-50 px-2 py-1 text-[11px] font-semibold text-fuchsia-700">${filtered.length} 条</span>
        </div>
        <div class="portal-video-list" data-video-list>
          ${filtered
            .map((it, idx) => {
              const title = escapeHtml(it.title || "");
              const coverHref = getBilibiliThumbnailUrl(it.cover_url || it.cover || "");
              const cover = escapeHtml(coverHref);
              const author = escapeHtml(it.author || "未知 UP");
              const time = escapeHtml((it.published_at || "").replaceAll("\n", " ").trim());
              const tag = escapeHtml(it.tag || "");
              const coverBox = cover
                ? `<img data-src="${cover}" alt="" class="h-full w-full object-cover" />`
                : `<div class="h-full w-full portal-skeleton"></div>`;
              return `<button type="button" class="portal-video-row" data-video-index="${idx}">
                <span class="portal-video-row-cover">${coverBox}</span>
                <span class="portal-video-row-body">
                  <span class="portal-video-row-title">${title}</span>
                  <span class="portal-video-row-meta">
                    ${tag ? `<span class="portal-video-row-tag">${tag}</span>` : ""}
                    <span class="truncate">${author}</span>
                    ${time ? `<span class="shrink-0 text-slate-400">${time}</span>` : ""}
                  </span>
                </span>
              </button>`;
            })
            .join("")}
        </div>
      </div>
    </div>`;
  if (previous) listEl.querySelector("[data-video-hero]").append(previous);
  bindVideoShowcase(listEl.querySelector(".portal-video-showcase"), filtered);
}

function parsePortalDateTime(value) {
  if (!value) return null;
  const dt = new Date(value);
  return Number.isNaN(dt.getTime()) ? null : dt;
}

function formatEventTime(value) {
  const dt = parsePortalDateTime(value);
  if (!dt) return "";
  return `${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}`;
}

function formatMonthTitle(date) {
  return `${date.getFullYear()} 年 ${date.getMonth() + 1} 月`;
}

function portalDateKey(date) {
  if (!date) return "";
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function getPortalEventHref(item) {
  const raw = String(item?.url || item?.source_url || "");
  if (/[\u0000-\u001f\u007f]/.test(raw)) return "";
  const href = sanitizeHref(raw);
  if (!href || href.startsWith("//") || href.includes("\\")) return "";
  try {
    const parsed = new URL(href, "https://wowdaily.cn");
    if (href.startsWith("/")) return parsed.origin === "https://wowdaily.cn" ? href : "";
    const host = parsed.hostname.replace(/^www\./, "");
    if (host === "wowhead.com" || host === "wowdaily.cn") return href;
  } catch (e) {}
  return "";
}

function normalizePortalDay(date) {
  const value = new Date(date);
  value.setHours(0, 0, 0, 0);
  return value;
}

function addPortalDays(date, days) {
  const value = new Date(date);
  value.setDate(value.getDate() + days);
  return value;
}

function diffPortalDays(start, end) {
  return Math.round((normalizePortalDay(end) - normalizePortalDay(start)) / 86400000);
}

function renderPortalEventLink(item, className, innerHtml) {
  const href = getPortalEventHref(item);
  if (!href) return `<span class="${className}">${innerHtml}</span>`;
  return `<a class="${className}" href="${escapeHtml(href)}" target="_blank" rel="noreferrer">${innerHtml}</a>`;
}

function portalEventStatusClasses(status) {
  const raw = String(status || "").trim();
  if (raw.includes("已结束")) {
    return {
      bar: "bg-slate-300 text-slate-700 ring-1 ring-slate-200",
      badge: "bg-slate-100 text-slate-600 border-slate-200",
    };
  }
  if (raw.includes("进行中")) {
    return {
      bar: "bg-emerald-500 text-white ring-1 ring-emerald-400/70",
      badge: "bg-emerald-100 text-emerald-800 border-emerald-200",
    };
  }
  if (raw.includes("即将开始")) {
    return {
      bar: "bg-sky-500 text-white ring-1 ring-sky-400/70",
      badge: "bg-sky-100 text-sky-800 border-sky-200",
    };
  }
  return {
    bar: "bg-indigo-500 text-white ring-1 ring-indigo-400/70",
    badge: "bg-indigo-100 text-indigo-800 border-indigo-200",
  };
}

// Calendar state is presentation-only; source records and shared date helpers stay untouched.
const PORTAL_ACTIVITY_STATE = { viewMonth: "", selectedDay: "", query: "" };

function activityCalendarToday() {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date());
  const value = (type) => parts.find((part) => part.type === type).value;
  return `${value("year")}-${value("month")}-${value("day")}`;
}

function activityCalendarDay(value) {
  return new Date(`${value}T00:00:00Z`);
}

function activityCalendarAdd(day, amount) {
  const date = activityCalendarDay(day);
  date.setUTCDate(date.getUTCDate() + amount);
  return date.toISOString().slice(0, 10);
}

function activityCalendarTime(value) {
  const raw = String(value || "");
  // API civil times are Beijing fields, never host-local Date input.
  const match = raw.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})?$/);
  if (!match) return null;
  const [, y, m, d, h, minute, second, fraction, zone] = match;
  const day = `${y}-${m}-${d}`;
  const civil = activityCalendarDay(day);
  if (+y < 1000 || Number.isNaN(civil.getTime()) || civil.toISOString().slice(0, 10) !== day || +h > 23 || +minute > 59 || +second > 59) return null;
  if (!zone) {
    if (fraction || raw[10] !== " ") return null;
    return { day, display: raw, order: Date.UTC(+y, +m - 1, +d, +h, +minute, +second) };
  }
  if (zone !== "Z" && (+zone.slice(1, 3) > 23 || +zone.slice(4, 6) > 59)) return null;
  const instant = new Date(`${day}T${h}:${minute}:${second}${fraction || ""}${zone}`);
  if (Number.isNaN(instant.getTime())) return null;
  const beijing = new Date(instant.getTime() + 8 * 3600000).toISOString();
  // Keep original aware source text too: exact precision/offset remains inspectable.
  return { day: beijing.slice(0, 10), display: `${beijing.slice(0, 10)} ${beijing.slice(11, 19)}${fraction || ""}（原值：${raw}）`, order: instant.getTime() + 8 * 3600000 };
}

function activityCalendarGrid(month) {
  const first = `${month}-01`;
  const date = activityCalendarDay(first);
  const offset = (date.getUTCDay() + 6) % 7;
  date.setUTCMonth(date.getUTCMonth() + 1, 0);
  const count = Math.ceil((offset + date.getUTCDate()) / 7) * 7;
  return Array.from({ length: count }, (_, index) => activityCalendarAdd(first, index - offset));
}

function activityCalendarRows(items) {
  return items.map((item) => {
    const start = activityCalendarTime(item.start_at);
    const end = activityCalendarTime(item.end_at);
    if (!start) return null;
    return { item, start, end, lastDay: end && end.order >= start.order ? end.day : start.day };
  }).filter(Boolean).sort((a, b) => a.start.order - b.start.order);
}

function activityCalendarStatus(status) {
  const raw = String(status || "").trim();
  if (raw === "进行中") return "active";
  if (raw === "即将开始") return "upcoming";
  if (raw === "已结束") return "ended";
  return "unknown";
}

function activityCalendarEvent(row) {
  const { item, start, end } = row;
  const status = String(item.status || "");
  const title = `<span class="portal-monthly-event-title">${escapeHtml(item.title || "未命名活动")}</span>`;
  const endDisplay = end?.display || item.end_at;
  const time = endDisplay ? `${start.display} – ${endDisplay}` : start.display;
  const range = `<span class="portal-monthly-time" title="${escapeHtml(time)}"><span>${escapeHtml(start.display)}</span>${endDisplay ? ` <span class="portal-monthly-time-sep">–</span> <span>${escapeHtml(endDisplay)}</span>` : ""}</span>`;
  const link = renderPortalEventLink(item, "portal-monthly-event-link", title);
  const badge = status ? `<span class="portal-monthly-status" data-status="${activityCalendarStatus(status)}">${escapeHtml(status)}</span>` : "";
  const indicator = item.summary ? '<span class="portal-monthly-chevron" aria-hidden="true"></span>' : "";
  const head = `<span class="portal-monthly-event-head">${link}${badge}${indicator}</span>`;
  if (!item.summary) return `<article class="portal-monthly-event">${head}${range}</article>`;
  return `<details class="portal-monthly-event">
    <summary class="portal-monthly-event-trigger">${head}${range}</summary>
    <div class="portal-monthly-summary">${escapeHtml(item.summary)}</div>
  </details>`;
}

function renderEvents(items) {
  const el = document.getElementById(SECTION_MAP.events.listId);
  if (!el) return;
  const all = activityCalendarRows(items || []);
  const query = getSearchQuery();
  const rows = activityCalendarRows(filterItems(items || [], query));
  const today = activityCalendarToday();
  const state = PORTAL_ACTIVITY_STATE;
  // Navigation uses the unfiltered collection, including the current month.
  const monthIndexOf = (key) => Number(key.slice(0, 4)) * 12 + Number(key.slice(5, 7)) - 1;
  const monthKeyOf = (index) => `${String(Math.floor(index / 12)).padStart(4, "0")}-${String(index % 12 + 1).padStart(2, "0")}`;
  const currentIndex = monthIndexOf(today.slice(0, 7));
  // Closed numerical ranges keep source duration intact without materializing
  // every month (or stepping past the four-digit source year boundary).
  const ranges = [[currentIndex, currentIndex], ...all.map((row) => [monthIndexOf(row.start.day), monthIndexOf(row.lastDay)])];
  const hasMonth = (key) => {
    const index = monthIndexOf(key);
    return ranges.some(([first, last]) => index >= first && index <= last);
  };
  const onDay = (day) => rows.filter((row) => row.start.day <= day && row.lastDay >= day);
  if (!state.selectedDay || (state.query !== query && !query)) {
    state.selectedDay = today;
    state.viewMonth = today.slice(0, 7);
  }
  if (query && state.query !== query && rows.length && !onDay(state.selectedDay).length) {
    state.selectedDay = onDay(today).length ? today : rows[0].start.day;
    state.viewMonth = state.selectedDay.slice(0, 7);
  }
  state.query = query;
  if (!hasMonth(state.viewMonth)) {
    state.viewMonth = today.slice(0, 7);
    state.selectedDay = today;
  }
  const month = state.viewMonth;
  const monthIndex = monthIndexOf(month);
  let previousIndex = null;
  let nextIndex = null;
  ranges.forEach(([first, last]) => {
    const before = Math.min(monthIndex - 1, last);
    const after = Math.max(monthIndex + 1, first);
    if (before >= first && (previousIndex === null || before > previousIndex)) previousIndex = before;
    if (after <= last && (nextIndex === null || after < nextIndex)) nextIndex = after;
  });
  const days = activityCalendarGrid(month);
  const weekdays = ["一", "二", "三", "四", "五", "六", "日"];
  const selected = onDay(state.selectedDay);
  const monthly = rows.filter((row) => row.start.day.slice(0, 7) <= month && row.lastDay.slice(0, 7) >= month);
  const [year, monthNumber] = month.split("-");
  const selectedDate = activityCalendarDay(state.selectedDay);
  const dateLabel = `${selectedDate.getUTCMonth() + 1}月${selectedDate.getUTCDate()}日 · 周${weekdays[(selectedDate.getUTCDay() + 6) % 7]}`;
  const empty = !items?.length ? "暂无活动数据" : query && !rows.length ? "无匹配活动" : "已收录活动中，当天暂无安排";
  el.innerHTML = `<div class="portal-monthly" aria-label="游戏活动日历">
    <div class="portal-monthly-calendar">
      <div class="portal-monthly-toolbar"><h3>${year} 年 ${Number(monthNumber)} 月</h3>
        <div class="portal-monthly-controls">
          <button type="button" data-cal-action="prev" aria-label="上个月" ${previousIndex === null ? "disabled" : ""}>‹</button>
          <button type="button" data-cal-action="today">回到今天</button>
          <button type="button" data-cal-action="next" aria-label="下个月" ${nextIndex === null ? "disabled" : ""}>›</button>
        </div>
      </div>
      <div class="portal-monthly-weekdays" aria-hidden="true">${weekdays.map((day) => `<span>周${day}</span>`).join("")}</div>
      <div class="portal-monthly-grid" role="group" aria-label="选择日期">${days.map((day) => {
        const events = onDay(day);
        const isToday = day === today;
        const isSelected = day === state.selectedDay;
        const outside = day.slice(0, 7) !== month;
        const enabled = hasMonth(day.slice(0, 7));
        const statuses = [...new Set(events.map((row) => activityCalendarStatus(row.item.status)))];
        return `<button type="button" class="portal-monthly-day${outside ? " is-outside" : ""}${isToday ? " is-today" : ""}" data-cal-day="${day}" aria-label="${day}，${events.length}项活动${isToday ? "，今天" : ""}" aria-pressed="${isSelected}" ${isToday ? 'aria-current="date"' : ""} tabindex="${isSelected ? 0 : -1}" ${enabled ? "" : "disabled"}>
          <span class="portal-monthly-number">${Number(day.slice(8))}</span>
          ${events.length ? `<span class="portal-monthly-count">${events.length}项<span class="portal-monthly-dots" aria-hidden="true">${statuses.map((status) => `<i data-status="${status}"></i>`).join("")}</span></span><span class="portal-monthly-preview">${escapeHtml(events[0].item.title || "")}</span>` : ""}
        </button>`;
      }).join("")}</div>
      <details class="portal-monthly-all"><summary>本月全部活动（${monthly.length}）</summary><div>${monthly.length ? monthly.map(activityCalendarEvent).join("") : `<p class="portal-monthly-empty">${query ? "无匹配活动" : "本月暂无已收录活动"}</p>`}</div></details>
    </div>
    <section class="portal-monthly-agenda" aria-label="选定日活动详情"><div class="portal-monthly-agenda-head"><h3>${dateLabel}${state.selectedDay === today ? '<span class="portal-monthly-today">今天</span>' : ""}</h3><p>${selected.length} 项活动${query ? " · 搜索结果" : ""}</p></div>
      <div class="portal-monthly-agenda-list">${selected.length ? selected.map(activityCalendarEvent).join("") : `<p class="portal-monthly-empty" role="status">${empty}</p>`}</div>
    </section>
  </div>`;
  el.onclick = (event) => {
    const description = event.target.closest(".portal-monthly-summary");
    if (description) description.parentElement.open = false;
  };
  const repaint = (selector) => {
    renderEvents(items);
    const control = el.querySelector(selector);
    const target = control && !control.disabled ? control : el.querySelector(`[data-cal-day="${state.selectedDay}"]`);
    target?.focus({ preventScroll: true });
  };
  el.querySelectorAll("[data-cal-action], [data-cal-day]").forEach((button) => {
    button.onclick = () => {
      if (button.disabled) return;
      const action = button.dataset.calAction;
      if (action) {
        const targetIndex = action === "prev" ? previousIndex : nextIndex;
        const target = action === "today" ? today.slice(0, 7) : targetIndex === null ? null : monthKeyOf(targetIndex);
        if (!target) return;
        state.viewMonth = target;
        state.selectedDay = target === today.slice(0, 7) ? today : `${target}-01`;
        repaint(`[data-cal-action="${action}"]`);
      } else {
        state.selectedDay = button.dataset.calDay;
        state.viewMonth = state.selectedDay.slice(0, 7);
        repaint(`[data-cal-day="${state.selectedDay}"]`);
      }
    };
    if (!button.dataset.calDay) return;
    button.onkeydown = (event) => {
      const day = button.dataset.calDay;
      const weekday = (activityCalendarDay(day).getUTCDay() + 6) % 7;
      const steps = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7, Home: -weekday, End: 6 - weekday };
      if (!(event.key in steps)) return;
      event.preventDefault();
      const target = activityCalendarAdd(day, steps[event.key]);
      if (!hasMonth(target.slice(0, 7))) return;
      state.selectedDay = target;
      state.viewMonth = target.slice(0, 7);
      repaint(`[data-cal-day="${target}"]`);
    };
  });
}

async function loadSection(key) {
  const ep = SECTION_MAP[key];
  if (!ep) return;
  const requestId = (PORTAL_STATE.sectionRequests[key] || 0) + 1;
  PORTAL_STATE.sectionRequests[key] = requestId;
  PORTAL_STATE.sectionFailures[key] = false;
  const current = () => PORTAL_STATE.sectionRequests[key] === requestId;

  if (ep.homeNews) {
    PORTAL_STATE.homeNews.status[key] = "loading";
    PORTAL_STATE.dataBySection[key] = [];
    renderHomeNews(key);
  } else if (ep.listId) renderSkeleton(ep.listId, key === "nga" ? 10 : 6);

  try {
    let url = ep.url;
    if (ep.homeNews) url = homeNewsUrl(key);
    if (key === "mplus_rankings") url = `${ep.url}?catalog=1`;
    const r = await fetchJson(url);
    if (!current()) return;
    if (ep.homeNews) {
      PORTAL_STATE.dataBySection[key] = r.data || [];
      PORTAL_STATE.homeNews.status[key] = r.snapshot?.state === "pending" ? "pending" : "ready";
      PORTAL_STATE.homeNews.snapshots[key] = r.snapshot || null;
      renderHomeNews(key);
    } else if (key === "daily_report") {
      PORTAL_STATE.dailyReport = r.data || null;
      PORTAL_STATE.dataBySection[key] = r.data || null;
      renderDailyReportCard();
    } else if (key === "today_in_wow") {
      PORTAL_STATE.wowToday = r.data || null;
      PORTAL_STATE.dataBySection[key] = r.data || null;
      renderWowTodayPanel();
    } else if (key === "videos") {
      renderVideos(r.data || {});
    } else if (key === "mplus_cutoffs") {
      const payload = r.data || {};
      const items = Array.isArray(payload.items) ? payload.items : [];
      PORTAL_STATE.dataBySection[key] = items;
      PORTAL_STATE.mplusCutoffsMeta = {
        season: String(payload.season || ""),
        updated_at: String(payload.updated_at || ""),
      };
      renderMplusCutoffs(ep.listId, { season: PORTAL_STATE.mplusCutoffsMeta.season, updated_at: PORTAL_STATE.mplusCutoffsMeta.updated_at, items });
    } else if (key === "mplus_rankings") {
      const payload = r.data || {};
      const dungeons = payload.dungeons || [];
      PORTAL_STATE.mplusRankingsPayload = payload;
      if (!dungeons.some((dungeon) => dungeon.slug === PORTAL_STATE.activeDungeon)) PORTAL_STATE.activeDungeon = "";
      renderMplusControls(dungeons);
      renderMplusSelection();
    } else if (key === "peak_spec_rankings") {
      const payload = r.data || {};
      PORTAL_STATE.dataBySection[key] = payload;
      renderPeakSpecControls(payload);
      renderPeakSpecGrid(ep.listId, payload);
      renderRankingSnapshotStatus(ep.listId, payload);
    } else if (key === "events") {
      PORTAL_STATE.dataBySection[key] = r.data || [];
      renderEvents(r.data || []);
    } else {
      PORTAL_STATE.dataBySection[key] = r.data || [];
      renderSimpleList(ep.listId, r.data || [], { limit: 20 });
      if (r.snapshot?.state === 'pending' && ep.listId) {
        const list = document.getElementById(ep.listId);
        if (list) list.innerHTML = `<div class="text-sm text-slate-500">${escapeHtml(r.snapshot.message || '新闻数据正在准备，请稍后重试。')}</div>`;
      }
    }
    renderTodayStrip();
    renderDailyReportCard();
  } catch (e) {
    if (current()) {
      PORTAL_STATE.sectionFailures[key] = true;
      if (ep.homeNews) {
        PORTAL_STATE.homeNews.status[key] = "error";
        renderHomeNews(key);
      }
      if (key === "today_in_wow") renderWowTodayPanel();
      if (key === "daily_report") renderDailyReportCard();
    }
    if (current() && ep.listId && !ep.homeNews) {
      const el = document.getElementById(ep.listId);
      if (el) el.innerHTML = `<div class="text-slate-500">加载失败</div>`;
    }
  } finally {
    if (current()) {
      PORTAL_STATE.todaySourcesSettled[key] = true;
      renderTodayStrip();
      if (key === "daily_report") renderDailyReportCard();
      updateSearchMeta();
    }
  }
}

function updateSearchMeta() {
  const meta = document.getElementById("portal-search-meta");
  if (!meta) return;
  const q = getSearchQuery();
  if (!q) {
    meta.textContent = "";
    return;
  }
  let total = 0;
  let shown = 0;
  Object.keys(SECTION_MAP).forEach((key) => {
    const ep = SECTION_MAP[key];
    if (!ep.listId) return;
    const rawItems = PORTAL_STATE.dataBySection[key] || [];
    const items = Array.isArray(rawItems)
      ? rawItems
      : (Array.isArray(rawItems?.items) ? rawItems.items : []);
    total += Array.isArray(items) ? items.length : 0;
    shown += ep.homeNews
      ? (PORTAL_STATE.homeNews.status[key] === "ready" ? items.filter(item => matchesHomeNews(item, q)).length : 0)
      : filterItems(items, q).length;
  });
  meta.textContent = `过滤结果：${shown}/${total}`;
}

function bindSearch() {
  if (PORTAL_STATE.searchBound) return;
  const input = document.getElementById("portal-search");
  if (input) {
    input.addEventListener("input", () => {
      PORTAL_STATE.query = input.value || "";
      Object.keys(SECTION_MAP).forEach((key) => {
        const ep = SECTION_MAP[key];
        if (ep.listId && PORTAL_STATE.dataBySection[key]) {
          if (ep.homeNews) {
            renderHomeNews(key);
          } else if (key === "mplus_rankings") {
            renderMplusSelection();
          } else if (key === "mplus_cutoffs") {
            renderMplusCutoffs(ep.listId, {
              season: PORTAL_STATE.mplusCutoffsMeta.season,
              updated_at: PORTAL_STATE.mplusCutoffsMeta.updated_at,
              items: PORTAL_STATE.dataBySection[key] || [],
            });
          } else if (key === "videos") {
            PORTAL_STATE.activeVideoIndex = 0;
            renderVideos({ tags: PORTAL_STATE.videoTags, items: PORTAL_STATE.dataBySection.videos || [] });
          } else if (key === "events") {
            renderEvents(PORTAL_STATE.dataBySection[key]);
          } else if (key === "peak_spec_rankings") {
            renderPeakSpecControls(PORTAL_STATE.dataBySection[key]);
            renderPeakSpecGrid(ep.listId, PORTAL_STATE.dataBySection[key]);
            renderRankingSnapshotStatus(ep.listId, PORTAL_STATE.dataBySection[key]);
          } else {
            renderSimpleList(ep.listId, PORTAL_STATE.dataBySection[key], { limit: 20 });
          }
        }
      });
      renderTodayStrip();
      updateSearchMeta();
    });
    PORTAL_STATE.searchBound = true;
  }
}

function bindPortalGuideInteractions() {
  if (document.documentElement.dataset.portalGuideBound === "1") return;
  document.documentElement.dataset.portalGuideBound = "1";
  document.addEventListener("click", (event) => {
    const control = event.target.closest("[data-portal-section]");
    if (!control) return;
    const sectionId = String(control.dataset.portalSection || "");
    const section = sectionId === "portal-topbar"
      ? document.querySelector(".portal-topbar")
      : document.getElementById(sectionId);
    if (!section) return;
    event.preventDefault();
    window.history.replaceState(null, "", `#${sectionId}`);
    scrollToPortalSection(section);
    const index = sectionDotSections.indexOf(section);
    if (index >= 0) setActiveSectionDot(index);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target;
    if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target?.isContentEditable) return;
    const input = document.getElementById("portal-search");
    if (!input) return;
    event.preventDefault();
    input.focus();
  });
}

async function loadHomepageSections(keys, concurrency = 3) {
  let next = 0;
  const workers = Array.from({length: Math.min(concurrency, keys.length)}, async () => {
    while (next < keys.length) {
      const key = keys[next++];
      // 单板块失败后仍处理队列中的其他板块。
      try { await loadSection(key); } catch (_) { /* 板块自身负责展示失败状态。 */ }
    }
  });
  await Promise.allSettled(workers);
}

async function loadAll() {
  bindSearch();
  bindHomeNewsControls();
  await Promise.allSettled([
    loadTools(),
    loadHomepageSections([
      "today_in_wow", "daily_report", ...homeNewsKeys(), "nga",
      "events", "videos", "mplus_cutoffs", "mplus_rankings", "peak_spec_rankings",
    ]),
  ]);
  updateSearchMeta();
}

function removeLogoWhiteBg(img) {
  if (!img || img.dataset.portalBgRemoved === "1") return;
  const w = img.naturalWidth || 0;
  const h = img.naturalHeight || 0;
  if (!w || !h) return;

  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.drawImage(img, 0, 0, w, h);

  const data = ctx.getImageData(0, 0, w, h);
  const px = data.data;
  for (let i = 0; i < px.length; i += 4) {
    const r = px[i];
    const g = px[i + 1];
    const b = px[i + 2];
    const a = px[i + 3];
    if (a === 0) continue;
    const max = Math.max(r, g, b);
    const min = Math.min(r, g, b);
    const lum = (r * 0.2126 + g * 0.7152 + b * 0.0722);
    const nearWhite = lum >= 246 && max - min <= 16;
    if (nearWhite) px[i + 3] = 0;
  }
  ctx.putImageData(data, 0, 0);

  img.src = canvas.toDataURL("image/png");
  img.dataset.portalBgRemoved = "1";
}

function bindLogoBackgroundRemoval() {
  const imgs = document.querySelectorAll(".portal-logo-img, .portal-hero-logo-img");
  imgs.forEach((img) => {
    if (!(img instanceof HTMLImageElement)) return;
    // OSS logos can display normally but canvas cannot read their cross-origin pixels.
    const doIt = () => {
      try { removeLogoWhiteBg(img); }
      catch (error) { if (error.name !== 'SecurityError') throw error; }
    };
    if (img.complete) doIt();
    else img.addEventListener("load", doIt, { once: true });
  });
}

document.addEventListener("DOMContentLoaded", () => {
  if (window.location.hash === "#section-simc-baselines") {
    window.location.replace("/portal/simc-benchmarks/");
    return;
  }
  if (window.location.hash === "#section-wow-skill-diff") {
    window.location.replace("/portal/wow-updates/");
    return;
  }
  if (window.location.hash === "#section-mythicstats") {
    window.location.replace("/portal/mplus/dps-rankings/?source=mythicstats");
    return;
  }
  bindLogoBackgroundRemoval();
  bindPortalGuideInteractions();
  initHomePtrCountdown();
  loadHomePtrNews();
  loadAll();
  initSectionDots();
});

/* ── section dot navigation (no scroll snapping) ── */
const SECTION_DOT_LABELS = {
  "portal-topbar": "搜索",
  "section-news": "今日动态",
  "section-nga": "社区与活动",
  "section-tools": "快捷链接",
};

const SECTION_DOT_PRIMARY_IDS = new Set([
  "portal-topbar",
  "section-news",
  "section-nga",
  "section-tools",
]);

let sectionDotSections = [];
let sectionDots = [];

function initSectionDots() {
  const container = document.getElementById("snap-dots");
  if (!container) return;
  sectionDotSections = Array.from(document.querySelectorAll(".snap-section")).filter((section) => {
    const key = section.id || (section.classList.contains("portal-topbar") ? "portal-topbar" : "");
    return SECTION_DOT_PRIMARY_IDS.has(key);
  });
  if (!sectionDotSections.length) return;

  sectionDotSections.forEach((section, index) => {
    const dot = document.createElement("button");
    dot.type = "button";
    dot.className = "snap-dot";
    dot.setAttribute("aria-label", getSectionDotLabel(section, index));

    const label = document.createElement("span");
    label.className = "snap-dot-label";
    label.textContent = getSectionDotLabel(section, index);
    dot.appendChild(label);

    dot.addEventListener("click", () => scrollToSectionDot(index));
    container.appendChild(dot);
    sectionDots.push(dot);
  });

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const index = sectionDotSections.indexOf(entry.target);
        if (index >= 0) setActiveSectionDot(index);
      });
    },
    { rootMargin: "-30% 0px -60% 0px", threshold: 0 }
  );
  sectionDotSections.forEach((section) => observer.observe(section));
  setActiveSectionDot(0);
}

function getSectionDotLabel(section, index) {
  const key = section.id || (section.classList.contains("portal-topbar") ? "portal-topbar" : "");
  return SECTION_DOT_LABELS[key] || "板块 " + (index + 1);
}

function setActiveSectionDot(index) {
  sectionDots.forEach((dot, dotIndex) => dot.classList.toggle("active", dotIndex === index));
}

function scrollToPortalSection(section) {
  if (!section) return;
  const headerHeight = document.querySelector(".portal-header")?.offsetHeight || 56;
  const bodyStyles = window.getComputedStyle(document.body);
  const bodyIsScroller = /^(auto|scroll)$/.test(bodyStyles.overflowY)
    && document.body.scrollHeight > document.body.clientHeight;
  const scroller = bodyIsScroller
    ? document.body
    : (document.scrollingElement || document.documentElement);
  const top = scroller.scrollTop + section.getBoundingClientRect().top - headerHeight - 8;
  scroller.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
}

function scrollToPortalSectionById(sectionId) {
  if (!sectionId) return;
  const section = document.getElementById(sectionId);
  if (!section) return;
  scrollToPortalSection(section);
  const index = sectionDotSections.indexOf(section);
  if (index >= 0) setActiveSectionDot(index);
}

function scrollToSectionDot(index) {
  const section = sectionDotSections[index];
  if (!section) return;
  scrollToPortalSection(section);
  setActiveSectionDot(index);
}
