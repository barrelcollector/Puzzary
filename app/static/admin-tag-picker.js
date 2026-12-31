(() => {
  function enhance(root) {
    const fieldName = root.dataset.tagField || "tag_ids";
    const chips = root.querySelector("[data-tag-chips]");
    const popover = root.querySelector("[data-tag-popover]");
    const search = root.querySelector("[data-tag-search]");
    const results = root.querySelector("[data-tag-results]");
    const more = root.querySelector("[data-more-tags]");
    let page = 1;
    let timer = null;
    let request = null;
    let active = -1;

    const selected = () => new Set([...chips.querySelectorAll("[data-tag-id]")].map(item => item.dataset.tagId));
    function emptyState() {
      chips.querySelector("[data-empty-tags]")?.remove();
      if (!chips.querySelector("[data-tag-id]")) {
        const empty = document.createElement("small");
        empty.dataset.emptyTags = "";
        empty.textContent = "No tags assigned.";
        chips.append(empty);
      }
    }
    function removeTag(event) {
      event.currentTarget.closest("[data-tag-id]")?.remove();
      emptyState();
    }
    function addTag(tag) {
      if (selected().has(String(tag.id))) return;
      chips.querySelector("[data-empty-tags]")?.remove();
      const chip = document.createElement("span");
      chip.className = "tag-chip";
      chip.dataset.tagId = String(tag.id);
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = fieldName;
      input.value = String(tag.id);
      const label = document.createElement("span");
      label.textContent = tag.label;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "tag-chip-remove";
      remove.dataset.removeTag = "";
      remove.setAttribute("aria-label", `Remove ${tag.label}`);
      remove.textContent = "×";
      remove.addEventListener("click", removeTag);
      chip.append(input, label, remove);
      chips.append(chip);
    }
    function setActive(next) {
      const options = [...results.querySelectorAll("button:not(:disabled)")];
      if (!options.length) return;
      active = Math.max(0, Math.min(options.length - 1, next));
      options.forEach((option, index) => option.classList.toggle("is-active", index === active));
      options[active].scrollIntoView({block: "nearest"});
    }
    function render(items, append) {
      if (!append) results.replaceChildren();
      const assigned = selected();
      items.forEach(tag => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "tag-picker-option";
        button.setAttribute("role", "option");
        button.disabled = assigned.has(String(tag.id));
        button.textContent = button.disabled ? `${tag.label} — assigned` : tag.label;
        button.addEventListener("click", () => {
          addTag(tag);
          button.disabled = true;
          button.textContent = `${tag.label} — assigned`;
          search.focus();
        });
        results.append(button);
      });
      if (!results.children.length) {
        const empty = document.createElement("p");
        empty.className = "muted";
        empty.textContent = "No matching tags.";
        results.append(empty);
      }
      active = -1;
    }
    async function load(nextPage = 1, append = false) {
      request?.abort();
      request = new AbortController();
      const params = new URLSearchParams({q: search.value.trim(), page: String(nextPage), limit: "20"});
      results.setAttribute("aria-busy", "true");
      try {
        if (root.dataset.tagPurpose) params.set("purpose", root.dataset.tagPurpose);
        const response = await fetch(`/api/admin/tags?${params}`, {signal: request.signal, headers: {Accept: "application/json"}});
        if (!response.ok) throw new Error("Tag search failed");
        const payload = await response.json();
        page = payload.page;
        render(payload.items, append);
        more.hidden = !payload.has_more;
      } catch (error) {
        if (error.name !== "AbortError") {
          results.textContent = "Tags could not be loaded. Try again.";
          more.hidden = true;
        }
      } finally {
        results.removeAttribute("aria-busy");
      }
    }

    root.querySelectorAll("[data-remove-tag]").forEach(button => button.addEventListener("click", removeTag));
    root.querySelector("[data-open-tag-picker]").addEventListener("click", () => {
      popover.hidden = false;
      search.focus();
      load();
    });
    root.querySelector("[data-close-tag-picker]").addEventListener("click", () => {
      popover.hidden = true;
      request?.abort();
    });
    more.addEventListener("click", () => load(page + 1, true));
    search.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => load(), 180);
    });
    search.addEventListener("keydown", event => {
      const options = [...results.querySelectorAll("button:not(:disabled)")];
      if (event.key === "ArrowDown") { event.preventDefault(); setActive(active + 1); }
      else if (event.key === "ArrowUp") { event.preventDefault(); setActive(active <= 0 ? options.length - 1 : active - 1); }
      else if (event.key === "Enter" && active >= 0) { event.preventDefault(); options[active]?.click(); }
      else if (event.key === "Escape") { popover.hidden = true; root.querySelector("[data-open-tag-picker]").focus(); }
    });
  }

  document.querySelectorAll("[data-tag-picker]").forEach(enhance);
})();
