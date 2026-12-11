(() => {
  const panel = document.querySelector("[data-offline-rules]");
  const downloads = window.PuzzaryDownloads;
  if (!panel || !downloads) return;
  const find = selector => panel.querySelector(selector);
  const editor = find("[data-rule-editor]");
  const form = find("[data-rule-form]");
  const filters = find("[data-rule-filters]");
  const result = find("[data-rule-preview]");
  const enabled = find("[data-rules-enabled]");
  const unmetered = find("[data-rules-unmetered]");
  const labels = {type: "Puzzle type", series: "Series", collection: "Collection", creator: "Creator",
    title: "Title", tag: "Tag", difficulty: "Difficulty", theme: "Theme"};
  const operators = {is: "Is", is_not: "Is not", in: "In", not_in: "Not in", is_empty: "Is empty",
    is_not_empty: "Is not empty", contains: "Contains", does_not_contain: "Does not contain", starts_with: "Starts with"};
  const groups = {condition: "Condition", all: "AND (all)", any: "OR (any)", not: "NOT (one)"};
  let account = null;
  let choices = {};
  let draft = null;
  let original = null;

  function element(tag, text = "", attributes = {}) {
    const node = document.createElement(tag);
    node.textContent = text;
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    return node;
  }

  function button(text, action, className = "ghost-button") {
    const control = element("button", text, {type: "button", class: className});
    control.addEventListener("click", action);
    return control;
  }

  function field(title, input) {
    const label = element("label", title);
    label.append(input);
    return label;
  }

  function choiceControl(items, value, multiple = false, label = "") {
    const select = element("select");
    select.multiple = multiple;
    if (multiple) select.size = 4;
    const chosen = new Set(Array.isArray(value) ? value : [value]);
    const complete = items.slice();
    for (const id of chosen) {
      if (id && !complete.some(item => item.id === id)) complete.push({id, label: "Unavailable (" + id + ")"});
    }
    if (!multiple && label) select.append(element("option", label, {value: ""}));
    for (const item of complete) {
      const option = element("option", item.label, {value: item.id});
      option.selected = chosen.has(item.id);
      select.append(option);
    }
    return select;
  }

  function mapChoices(items) {
    return Object.entries(items).map(([id, label]) => ({id, label}));
  }

  const valuesOf = select => [...select.selectedOptions].map(option => option.value).filter(Boolean);
  const defaultCondition = () => ({op: "condition", field: "title", comparison: "contains", values: []});

  function groupNode(node, update, depth = 1) {
    const card = element("div", "", {class: "offline-rule-node"});
    const kind = choiceControl(mapChoices(groups).filter(item => depth < 5 || item.id === "condition"), node.op);
    kind.addEventListener("change", () => {
      update(kind.value === "condition" ? defaultCondition() : {op: kind.value, children: [defaultCondition()]});
      renderFilters();
    });
    card.append(field("Expression", kind));
    if (node.op !== "condition") {
      node.children.forEach((child, index) => {
        const nested = groupNode(child, replacement => { node.children[index] = replacement; }, depth + 1);
        if (node.children.length > 1) nested.append(button("Remove condition or group", () => {
          node.children.splice(index, 1);
          renderFilters();
        }));
        card.append(nested);
      });
      if (node.op !== "not" && node.children.length < 12) card.append(button("Add condition or group", () => {
        node.children.push(defaultCondition());
        renderFilters();
      }));
      return card;
    }

    const fields = element("div", "", {class: "offline-rule-selects"});
    const fieldName = choiceControl(mapChoices(labels), node.field);
    fieldName.addEventListener("change", () => {
      node.field = fieldName.value;
      node.comparison = "is";
      node.values = [];
      renderFilters();
    });
    const comparisons = mapChoices(operators).filter(item => !choices[node.field] ||
      !["contains", "does_not_contain", "starts_with"].includes(item.id));
    const comparison = choiceControl(comparisons, node.comparison);
    comparison.addEventListener("change", () => {
      node.comparison = comparison.value;
      node.values = comparison.value.endsWith("empty") ? [] : node.values.slice(0, 1);
      renderFilters();
    });
    fields.append(field("Field", fieldName), field("Comparison", comparison));
    const multiple = ["in", "not_in"].includes(node.comparison);
    if (!node.comparison.endsWith("empty")) {
      if (choices[node.field]) {
        const chosen = choiceControl(choices[node.field], node.values, multiple, "Select a value");
        chosen.addEventListener("change", () => { node.values = valuesOf(chosen); result.textContent = ""; });
        fields.append(field(multiple ? "Values" : "Value", chosen));
      } else {
        const input = multiple ? element("textarea", "", {rows: "3"}) : element("input", "", {maxlength: "80"});
        input.value = node.values.join("\n");
        input.addEventListener("input", () => {
          node.values = multiple ? input.value.split("\n").map(value => value.trim()).filter(Boolean) : [input.value];
          result.textContent = "";
        });
        fields.append(field(multiple ? "Values, one per line" : "Value", input));
      }
    }
    card.append(fields);
    return card;
  }

  function renderFilters() {
    result.textContent = "";
    filters.replaceChildren();
    if (form.elements.mode.value === "advanced") {
      draft.advanced ||= {op: "all", children: [defaultCondition()]};
      filters.append(groupNode(draft.advanced, node => { draft.advanced = node; }));
      return;
    }
    const simple = element("div", "", {class: "offline-rule-selects"});
    const hint = element("p", "Downloads match any selected type, series, collection, or standalone puzzle.");
    for (const [key, choiceKey, title] of [["types", "type", "Puzzle types"], ["series", "series", "Series"],
      ["collections", "collection", "Collections"]]) {
      const select = choiceControl(choices[choiceKey] || [], draft.simple[key], true);
      select.addEventListener("change", () => { draft.simple[key] = valuesOf(select); result.textContent = ""; });
      simple.append(field(title, select));
    }
    const check = element("input", "", {type: "checkbox"});
    check.checked = draft.simple.standalone;
    check.addEventListener("change", () => { draft.simple.standalone = check.checked; result.textContent = ""; });
    const standalone = element("label", "", {class: "check-row"});
    standalone.append(check, " Include standalone puzzles (no series or collection)");
    filters.append(hint, simple, standalone);
  }

  function summary(rule) {
    const lookup = (key, id) => choices[key]?.find(item => item.id === id)?.label || id;
    const describe = node => node.op === "condition"
      ? [labels[node.field], operators[node.comparison], node.values.map(id => lookup(node.field, id)).join(", ")].join(" ").trim()
      : node.op === "not" ? "NOT (" + describe(node.children[0]) + ")"
        : "(" + node.children.map(describe).join(node.op === "all" ? " AND " : " OR ") + ")";
    if (rule.mode === "advanced") return describe(rule.advanced);
    const options = [
      ...rule.simple.types.map(id => lookup("type", id)),
      ...rule.simple.series.map(id => lookup("series", id)),
      ...rule.simple.collections.map(id => lookup("collection", id)),
    ];
    if (rule.simple.standalone) options.push("Standalone puzzles");
    return options.join(" or ") || "No filters selected";
  }

  function validDraft(node) {
    if (!node) return false;
    if (node.op !== "condition") return node.children.length > 0 && node.children.every(validDraft);
    return node.comparison.endsWith("empty") || node.values.some(value => value.trim());
  }

  function value() {
    return {
      name: form.elements.name.value, enabled: form.elements.enabled.checked, mode: form.elements.mode.value,
      simple: draft.simple,
      advanced: form.elements.mode.value === "advanced" || validDraft(draft.advanced) ? draft.advanced : null,
    };
  }

  async function open(rule, scope, duplicate = false) {
    try {
      choices = await downloads.api("/choices");
      draft = rule ? structuredClone(rule) : {simple: {types: [], series: [], collections: [], standalone: false}, advanced: null};
      original = rule && !duplicate ? {id: rule.id, scope} : null;
      form.elements.name.value = duplicate ? ("Copy of " + rule.name).slice(0, 80) : rule?.name || "";
      form.elements.enabled.checked = rule?.enabled ?? true;
      form.elements.mode.value = rule?.mode || "simple";
      form.elements.scope.value = scope;
      renderFilters();
      editor.hidden = false;
      form.elements.name.focus();
    } catch (error) { find("[data-rules-status]").textContent = error.message; }
  }

  async function write(rule, id, scope) {
    if (scope === "account") {
      await downloads.refresh();
      await downloads.api("/rules/" + id, "PUT", rule);
    } else {
      const local = downloads.device();
      const rules = (local.rules || []).filter(item => item.id !== id);
      if (rules.length >= 20) throw new Error("Save up to 20 rules on this device.");
      downloads.saveDevice({rules: [...rules, {id, ...rule}]});
    }
  }

  async function remove(id, scope) {
    if (scope === "account") {
      await downloads.refresh();
      await downloads.api("/rules/" + id, "DELETE");
    } else {
      downloads.saveDevice({rules: (downloads.device().rules || []).filter(rule => rule.id !== id)});
    }
  }

  async function update(action, control) {
    control.disabled = true;
    try {
      await action();
      await downloads.refresh();
      downloads.retry();
    } catch (error) { find("[data-rules-status]").textContent = error.message; }
    finally { control.disabled = false; }
  }

  form.elements.mode.addEventListener("change", renderFilters);
  find("[data-rule-cancel]").addEventListener("click", () => { editor.hidden = true; });
  find("[data-rules-add]").addEventListener("click", () => open(null, "device"));
  find("[data-rules-retry]").addEventListener("click", () => downloads.retry());
  find("[data-rules-reset-exclusions]").addEventListener("click", () => {
    downloads.saveDevice({exclude: []});
    downloads.retry();
  });
  enabled.addEventListener("change", () => update(() => downloads.api("/enabled", "PUT", {enabled: enabled.checked}), enabled));
  unmetered.addEventListener("change", () => {
    downloads.saveDevice({unmetered: unmetered.checked});
    downloads.retry();
  });

  find("[data-rule-preview-button]").addEventListener("click", async event => {
    const control = event.currentTarget;
    if (!form.reportValidity()) return;
    control.disabled = true;
    try {
      const settings = value();
      const preview = await downloads.api("/preview", "POST", settings);
      result.textContent = preview.count + " matching puzzles." +
        (preview.puzzles.length ? " " + preview.puzzles.map(puzzle => puzzle.title).join(", ") : "") +
        " Filters: " + summary(settings) + ".";
    } catch (error) { result.textContent = error.message; }
    finally { control.disabled = false; }
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const control = event.submitter || form.querySelector('[type="submit"]');
    control.disabled = true;
    try {
      const settings = value();
      await downloads.api("/preview", "POST", settings);
      const id = original?.id || crypto.randomUUID();
      const scope = form.elements.scope.value;
      await write(settings, id, scope);
      if (original && original.scope !== scope) await remove(id, original.scope);
      editor.hidden = true;
      await downloads.refresh();
      downloads.retry();
    } catch (error) { result.textContent = error.message; }
    finally { control.disabled = false; }
  });

  const ruleRows = new Map();

  function makeRuleRow(initialRule, scope) {
    const row = element("article", "", {class: "row"});
    const text = element("span");
    const name = element("strong"), criteria = element("small"), status = element("small");
    text.append(name, criteria, status);
    const actions = element("div", "", {class: "action-row"});
    const entry = {row, rule: initialRule, name, criteria, status};
    entry.toggle = button("", event => {
      const {id, ...settings} = entry.rule;
      update(() => write({...settings, enabled: !settings.enabled}, id, scope), event.currentTarget);
    });
    actions.append(
      button("Edit", () => open(entry.rule, scope)),
      button("Duplicate", () => open(entry.rule, scope, true)),
      entry.toggle,
      button("Delete", event => update(() => remove(entry.rule.id, scope), event.currentTarget)),
    );
    row.append(text, actions);
    return entry;
  }

  function render(view, settings, local) {
    account = settings;
    enabled.disabled = !account;
    enabled.checked = !!account?.enabled;
    unmetered.checked = !!local.unmetered;
    find("[data-rules-reset-exclusions]").hidden = !local.exclude?.length;
    find("[data-rules-status]").textContent = view.message || "";
    const sync = view.lastCheck ? "Last checked " + new Date(view.lastCheck).toLocaleString() : "Waiting for an online check.";
    find("[data-rules-sync]").textContent = sync + (view.total ? " · " + view.total + " requested on this device" : "") +
      (view.pending ? " · " + view.pending + " pending" : "");
    const list = find("[data-rules-list]");
    const currentRules = new Set();
    for (const [scope, rules] of [["device", local.rules || []], ["account", account?.rules || []]]) {
      for (const rule of rules) {
        const identity = scope + ":" + rule.id;
        currentRules.add(identity);
        const count = view.counts[identity];
        const downloaded = view.matches.filter(item => item.rules.includes(identity) && view.saved?.includes(item.id)).length;
        let entry = ruleRows.get(identity);
        if (!entry) {
          entry = makeRuleRow(rule, scope);
          ruleRows.set(identity, entry);
          list.append(entry.row);
        }
        entry.rule = rule;
        entry.name.textContent = rule.name;
        entry.criteria.textContent = summary(rule);
        entry.status.textContent = (scope === "device" ? "This device" : "All applicable devices") + " · " +
          (rule.enabled ? "Enabled" : "Disabled") + (count === undefined ? "" : " · " + count + " matches") +
          (account?.enabled && rule.enabled ? " · " + downloaded + " saved here" : "");
        const toggle = rule.enabled ? "Disable" : "Enable";
        if (entry.toggle.textContent !== toggle) entry.toggle.textContent = toggle;
      }
    }
    for (const [identity, entry] of ruleRows) {
      if (!currentRules.has(identity)) {
        entry.row.remove();
        ruleRows.delete(identity);
      }
    }
    const empty = list.querySelector("[data-rules-empty]");
    if (currentRules.size > 0) empty?.remove();
    else if (!empty) list.append(element("p", "No auto-download rules yet.", {"class": "muted", "data-rules-empty": ""}));
    const pins = find("[data-rules-pins]");
    const signature = JSON.stringify((account?.pins || []).map(id => [
      id, view.matches.find(item => item.id === id)?.title, view.saved?.includes(id) || false,
    ]));
    if (pins.dataset.state === signature) return;
    pins.dataset.state = signature;
    pins.replaceChildren();
    for (const id of account?.pins || []) {
      const row = element("article", "", {class: "row"});
      const match = view.matches.find(item => item.id === id);
      const label = element("span");
      label.append(element("strong", match?.title || id),
        element("small", view.saved?.includes(id) ? "Saved on this device" : "Requested for all applicable devices"));
      row.append(label, button("Unmark", event => update(() => downloads.mark(id, "account", false), event.currentTarget)));
      pins.append(row);
    }
    if (!pins.children.length) pins.append(element("p", "Mark a puzzle for all applicable devices from its play page.", {class: "muted"}));
  }

  downloads.subscribe(render);
  if (navigator.onLine) downloads.api("/choices").then(value => {
    choices = value;
    if (account) downloads.refresh().catch(() => {});
  }).catch(() => {});
})();
