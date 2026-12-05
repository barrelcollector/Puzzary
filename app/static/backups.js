document.addEventListener('submit', (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !form.dataset.backupOperation) return;
  const status = form.querySelector('[data-backup-status]');
  if (status) status.textContent = form.dataset.backupOperation;
});
