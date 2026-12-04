(() => {
  const sending = new WeakSet();
  const errorPanels = new WeakMap();
  let nextErrorId = 0;

  function clearErrors(form) {
    const previous = errorPanels.get(form);
    if (!previous) return;
    previous.details.forEach(({ control, describedBy, invalid }) => {
      if (describedBy === null) control.removeAttribute("aria-describedby");
      else control.setAttribute("aria-describedby", describedBy);
      if (invalid === null) control.removeAttribute("aria-invalid");
      else control.setAttribute("aria-invalid", invalid);
    });
    previous.panel.remove();
    errorPanels.delete(form);
  }

  function showErrors(form, errors, { reference, signIn } = {}) {
    if (form.hasAttribute("data-creation-form")) form.dataset.creationDirty = "true";
    const panel = document.createElement("div");
    panel.className = "notice danger web-form-errors";
    panel.tabIndex = -1;
    panel.setAttribute("role", "alert");
    const list = document.createElement("ul");
    const details = [];
    errors.forEach(({ field, message }) => {
      const item = document.createElement("li");
      const control = field && form.elements.namedItem(field);
      const label = control?.labels?.[0];
      const labelText = label?.firstChild?.textContent.trim();
      item.textContent = labelText ? `${labelText}: ${message}` : message;
      if (control instanceof HTMLElement) {
        item.id = `web-form-error-${++nextErrorId}`;
        const describedBy = control.getAttribute("aria-describedby");
        details.push({ control, describedBy, invalid: control.getAttribute("aria-invalid") });
        control.setAttribute("aria-describedby", [describedBy, item.id].filter(Boolean).join(" "));
        control.setAttribute("aria-invalid", "true");
      }
      list.append(item);
    });
    panel.append(list);
    if (reference) {
      const note = document.createElement("p");
      note.textContent = `Reference ${reference}`;
      panel.append(note);
    }
    if (signIn) {
      const login = document.createElement("a");
      login.href = signIn;
      login.textContent = "Sign in in a new tab";
      login.target = "_blank";
      login.rel = "noopener";
      panel.append(login);
    }
    form.prepend(panel);
    errorPanels.set(form, { panel, details });
    panel.focus();
  }

  function clearPasswords(form) {
    for (const field of form.querySelectorAll('input[type="password"]')) field.value = "";
  }

  document.addEventListener("submit", async event => {
    const form = event.target;
    if (event.defaultPrevented || !(form instanceof HTMLFormElement) || !form.hasAttribute("data-web-form")) return;
    const submitter = event.submitter;
    // Named inputs can shadow properties such as form.action.
    const method = submitter?.getAttribute("formmethod") || form.getAttribute("method") || "get";
    const target = submitter?.getAttribute("formtarget") || form.getAttribute("target");
    const destination = submitter?.getAttribute("formaction") || form.getAttribute("action");
    const action = new URL(destination || location.href, document.baseURI);
    if (method.toLowerCase() !== "post" || (target && target !== "_self") || action.origin !== location.origin) return;

    event.preventDefault();
    if (sending.has(form)) return;
    sending.add(form);
    const formData = new FormData(form);
    if (submitter?.name) formData.append(submitter.name, submitter.value);
    const encoding = submitter?.getAttribute("formenctype") || form.getAttribute("enctype");
    const body = encoding === "multipart/form-data" ? formData : new URLSearchParams(formData);
    form.setAttribute("aria-busy", "true");
    clearErrors(form);
    const status = form.querySelector("[data-save-status]");
    const controller = status ? new AbortController() : null;
    const announce = status ? setTimeout(() => { status.textContent = "Saving…"; }, 250) : null;
    const timeout = controller ? setTimeout(() => controller.abort(), 30000) : null;
    try {
      const response = await fetch(action, {
        method: "POST",
        headers: { "X-Puzzary-Web-Form": "1", Accept: "application/json" },
        credentials: "same-origin",
        redirect: "manual",
        signal: controller?.signal,
        body,
      });
      const result = response.headers.get("content-type")?.includes("application/json") ? await response.json() : null;
      if (response.ok && typeof result?.location === "string") {
        const next = new URL(result.location, location.origin);
        if (next.origin !== location.origin) throw new Error("Unexpected redirect");
        if (/\/login\/?$/.test(next.pathname) && !/\/login\/?$/.test(action.pathname)) {
          clearPasswords(form);
          showErrors(form, [{ message: "Your session expired. Sign in again, then retry this form." }],
            { signIn: next.href });
          return;
        }
        if (next.pathname === location.pathname && next.search === location.search && next.hash) {
          history.replaceState(null, "", next.href);
          location.reload();
        } else {
          location.assign(next.href);
        }
        return;
      }
      clearPasswords(form);
      const errors = Array.isArray(result?.errors) && result.errors.length
        ? result.errors
        : [{ message: "Puzzary returned an unexpected response. Check whether your changes were saved before trying again." }];
      showErrors(form, errors, { reference: result?.reference });
    } catch (error) {
      clearPasswords(form);
      showErrors(form, [{ message: error.name === "AbortError"
        ? "The save took too long. Check whether your changes were saved before retrying."
        : "Could not get a response from Puzzary. Check your connection and whether your changes were saved before trying again." }]);
    } finally {
      clearTimeout(announce);
      clearTimeout(timeout);
      if (status) status.textContent = "";
      sending.delete(form);
      form.removeAttribute("aria-busy");
    }
  });
})();
