(() => {
  const link = document.querySelector('[data-puzzle-print-link]');
  if (!link) return;
  link.addEventListener('click', async event => {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const flush = window.PuzzaryPrintState?.flush || window.PuzzaryGroup?.flush;
    if (typeof flush !== 'function') return;
    event.preventDefault();
    link.setAttribute('aria-disabled', 'true');
    const label = link.textContent;
    link.textContent = 'Saving...';
    try {
      if (await flush() === false) throw new Error('save failed');
      location.assign(link.href);
    } catch (_error) {
      link.removeAttribute('aria-disabled');
      link.textContent = label;
      window.alert('Current puzzle progress could not be saved. Try opening the print preview again while connected.');
    }
  });
})();
