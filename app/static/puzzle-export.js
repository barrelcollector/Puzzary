(() => {
  const dialog = document.getElementById("puzzle-export-dialog");
  const opener = document.querySelector("[data-puzzle-export-open]");
  if (!dialog || !opener) return;

  const status = dialog.querySelector("[data-export-status]");
  const buttons = [...dialog.querySelectorAll("[data-export-variant]")];
  const renderers = new Map();
  const mimeTypes = new Map([["png", "image/png"], ["jpeg", "image/jpeg"]]);
  let busy = false;
  let lastAvailability = "";

  function update() {
    let unavailable = "";
    for (const button of buttons) {
      const renderer = renderers.get(button.dataset.exportVariant);
      const reason = renderer ? renderer.unavailableReason() : "Image export is unavailable.";
      button.disabled = busy || Boolean(reason) || !mimeTypes.has(button.dataset.exportFormat);
      unavailable ||= reason;
    }
    return unavailable;
  }

  window.PuzzaryExport = {
    refresh() {
      if (!dialog.open || busy) return;
      const availability = update();
      if (availability !== lastAvailability) status.textContent = availability;
      lastAvailability = availability;
    },
    register(variant, renderer) {
      if (buttons.some(button => button.dataset.exportVariant === variant)) {
        renderers.set(variant, renderer);
        update();
      }
    },
  };

  opener.hidden = false;
  opener.addEventListener("click", () => {
    lastAvailability = update();
    status.textContent = lastAvailability;
    if (!dialog.open) dialog.showModal();
  });
  dialog.addEventListener("close", () => opener.focus());

  for (const button of buttons) {
    button.addEventListener("click", async () => {
      const {exportVariant: variant, exportFormat: format} = button.dataset;
      const renderer = renderers.get(variant);
      const mime = mimeTypes.get(format);
      if (busy || !renderer || !mime || renderer.unavailableReason()) return;
      busy = true;
      update();
      status.textContent = "Preparing image…";
      try {
        const blob = await renderer.render(mime);
        if (!(blob instanceof Blob) || blob.type !== mime || !blob.size) {
          throw new Error("The requested image format could not be created.");
        }
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        const filePart = value => value.replace(/[^a-z0-9_-]/gi, "-");
        link.href = url;
        link.download = "puzzary-" + filePart(dialog.dataset.puzzleId) + "-" + filePart(variant) + "." + format;
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
        status.textContent = "Image download started.";
      } catch (error) {
        status.textContent = error?.message || "The image could not be exported.";
      } finally {
        busy = false;
        update();
        if (dialog.open && !button.disabled) button.focus();
      }
    });
  }
})();
