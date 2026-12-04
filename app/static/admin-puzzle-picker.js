document.querySelectorAll("[data-admin-puzzle-picker]").forEach(picker => {
  const query = picker.querySelector("[data-puzzle-query]");
  const options = picker.querySelector("[data-puzzle-options]");
  const previous = picker.querySelector("[data-puzzle-prev]");
  const next = picker.querySelector("[data-puzzle-next]");
  const status = picker.querySelector("[data-puzzle-search-status]");
  const initialOption = options.querySelector('option[value=""]');
  let offset = 0, debounce, controller;

  async function load(target) {
    controller?.abort();
    const request = new AbortController();
    controller = request;
    const timeout = setTimeout(() => request.abort(), 10000);
    const params = new URLSearchParams({purpose: picker.dataset.adminPuzzlePicker, q: query.value, offset: target});
    status.textContent = "Searching…";
    options.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(`/admin/puzzle-options?${params}`, {signal: request.signal});
      if (response.status === 401 || response.redirected) throw new Error("Sign in again to search.");
      if (!response.ok) throw new Error("Puzzle search failed. Change the search or try again.");
      const result = await response.json();
      if (controller !== request) return;
      const rows = result.items.map(item => new Option(item.label, item.id));
      if (initialOption) rows.unshift(initialOption);
      options.replaceChildren(...rows);
      options.dispatchEvent(new CustomEvent("puzzle-options-loaded", {detail: result.items}));
      offset = result.offset;
      previous.hidden = offset === 0;
      next.hidden = !result.has_more;
      status.textContent = result.items.length ? "" : "No matches on this page.";
    } catch (error) {
      if (controller === request) {
        status.textContent = request.signal.aborted ? "Search timed out. Try again." : error.message;
      }
    } finally {
      clearTimeout(timeout);
      if (controller === request) options.removeAttribute("aria-busy");
    }
  }

  query.addEventListener("input", () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => load(0), 250);
  });
  previous.addEventListener("click", () => load(Math.max(0, offset - 30)));
  next.addEventListener("click", () => load(offset + 30));
});
