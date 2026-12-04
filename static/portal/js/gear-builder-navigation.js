// One history entry per branch switch. Each visit owns its DOM, requests and draft.
(() => {
  "use strict";
  function start(mount) {
    let root = document.getElementById("gear-builder-root");
    const shell = root.cloneNode(true);
    const initialPath = location.pathname;
    const canonical = root.querySelector("main").dataset.pageUrl;
    let lifetime;

    function activate(focus = false) {
      if (lifetime) {
        lifetime.abort();
        const next = shell.cloneNode(true);
        root.replaceWith(next);
        root = next;
      }
      lifetime = new AbortController();
      const {signal} = lifetime;
      const params = new URLSearchParams(location.search);
      const branch = params.get("branch") === "ptr" ? "ptr" : "retail";
      const page = root.querySelector("main");
      page.dataset.branch = branch;
      if (location.pathname !== initialPath) delete page.dataset.initialShareToken;
      document.title = `${branch === "ptr" ? "12.2 PTR " : ""}职业配装器 - WowDaily.cn`;
      root.querySelectorAll("[data-for-branch]").forEach(node => {
        if (node.dataset.forBranch !== branch) node.remove();
      });
      for (const button of root.querySelectorAll("[data-game-branch]")) {
        const selected = button.dataset.gameBranch === branch;
        button.setAttribute("aria-selected", String(selected));
        button.tabIndex = selected ? 0 : -1;
        if (selected && focus) button.focus({preventScroll: true});
        button.addEventListener("click", () => {
          if (selected) return;
          const url = new URL(canonical, location.origin);
          if (button.dataset.gameBranch === "ptr") url.searchParams.set("branch", "ptr");
          history.pushState({gearSelection: history.state?.gearSelection}, "", url);
          activate(true);
        });
      }
      root.addEventListener("keydown", event => {
        const tab = event.target.closest('[role="tab"]');
        if (!tab || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        const tabs = [...tab.closest('[role="tablist"]').querySelectorAll('[role="tab"]')];
        const index = tabs.indexOf(tab);
        const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
          : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        event.preventDefault();
        tabs[next].focus();
        tabs[next].click();
      });
      mount({signal, shareImported: history.state?.gearShareImported === true,
        markShareImported() {
          if (!signal.aborted) history.replaceState({...history.state, gearShareImported: true}, "");
        }, selection: history.state?.gearSelection || {
        className: params.get("class"), specName: params.get("spec"),
      }, remember(className, specName) {
        const previous = history.state?.gearSelection;
        if (!signal.aborted && (previous?.className !== className || previous?.specName !== specName)) {
          history.replaceState({...history.state, gearSelection: {className, specName}}, "");
        }
      }});
    }
    activate();
    window.addEventListener("popstate", () => activate(root.contains(document.activeElement)));
  }
  window.WowGearNavigation = {start};
})();
