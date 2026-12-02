(() => {
  const switcher = document.querySelector("[data-layout-switcher]");
  if (!switcher) return;
  let dirty = false;
  let submitting = false;
  document.querySelectorAll(".admin-main form").forEach(form => {
    form.addEventListener("input", () => { dirty = true; });
    form.addEventListener("change", () => { dirty = true; });
    form.addEventListener("submit", () => { submitting = true; });
  });
  switcher.addEventListener("submit", event => {
    if (dirty && !window.confirm("Switch layouts and discard unsaved changes on this page?")) {
      event.preventDefault();
      return;
    }
    submitting = true;
  });
  window.addEventListener("beforeunload", event => {
    if (!dirty || submitting) return;
    event.preventDefault();
    event.returnValue = "";
  });
})();
