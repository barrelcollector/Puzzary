(() => {
  const page = document.querySelector("[data-puzzle-page]");
  if (!page) return;

  const focusToggle = page.querySelector("[data-puzzle-focus-toggle]");
  const secondary = page.querySelector("[data-puzzle-secondary]");
  const secondaryToggle = page.querySelector("[data-puzzle-secondary-toggle]");
  const narrowScreen = window.matchMedia("(max-width: 960px)");
  const scope = document.body.dataset.userScope || "anonymous";
  const storageKey = `puzzary.puzzle-focus-mode:${scope}`;
  page.classList.add("puzzle-responsive-ready");

  function storedFocusMode() {
    try {
      return window.localStorage.getItem(storageKey) === "true";
    } catch (_error) {
      return false;
    }
  }

  function saveFocusMode(active) {
    try {
      window.localStorage.setItem(storageKey, active ? "true" : "false");
    } catch (_error) {
      // The layout still works when browser storage is unavailable.
    }
  }

  function applyFocusMode() {
    const available = narrowScreen.matches;
    const active = available && storedFocusMode();
    focusToggle.hidden = !available;
    focusToggle.setAttribute("aria-pressed", active ? "true" : "false");
    focusToggle.textContent = active ? "Exit focus" : "Focus mode";
    document.body.classList.toggle("puzzle-focus-mode", active);
  }

  function applySecondaryState(expanded) {
    const activeGroup = secondary.dataset.activeGroup === "true";
    const effectiveExpanded = activeGroup || expanded;
    secondary.dataset.expanded = effectiveExpanded ? "true" : "false";
    secondaryToggle.setAttribute("aria-expanded", effectiveExpanded ? "true" : "false");
    secondaryToggle.textContent = effectiveExpanded && !activeGroup
      ? "Hide details, Group Solve & series"
      : activeGroup
        ? "Group Solve controls"
        : "Details, Group Solve & series";
  }

  focusToggle.addEventListener("click", () => {
    const active = focusToggle.getAttribute("aria-pressed") !== "true";
    saveFocusMode(active);
    applyFocusMode();
  });

  secondaryToggle.addEventListener("click", () => {
    applySecondaryState(secondary.dataset.expanded !== "true");
  });

  function applyResponsiveState() {
    applyFocusMode();
    secondaryToggle.hidden = !narrowScreen.matches || secondary.dataset.activeGroup === "true";
    applySecondaryState(secondary.dataset.expanded === "true");
  }

  narrowScreen.addEventListener?.("change", applyResponsiveState);
  applyResponsiveState();
})();
