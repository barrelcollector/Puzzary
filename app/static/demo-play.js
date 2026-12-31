(() => {
  const board = document.querySelector("[data-demo-play]");
  const completion = document.getElementById("demo-completion");
  if (!board || !completion) return;
  for (const element of board.querySelectorAll("[data-progress-url]")) {
    element.dataset.progressUrl = board.dataset.demoProgress;
  }
  for (const element of board.querySelectorAll(".takuzu-hint, [data-reveal-entry], #reveal-solution")) {
    element.hidden = true;
  }
  window.PuzzaryCelebrate = {
    complete() { completion.hidden = false; },
    reset() { completion.hidden = true; },
  };
})();
