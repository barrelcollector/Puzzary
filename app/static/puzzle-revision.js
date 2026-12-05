(() => {
  const board = document.querySelector("[data-puzzle-play-version]");
  if (!board || !window.fetch) return;

  const target = `/api/puzzles/${encodeURIComponent(board.dataset.puzzleId)}/`;
  const playRoutes = new Set(["actions", "activity", "attempts", "progress", "reset"]);
  const fetch = window.fetch.bind(window);
  window.fetch = (input, options) => {
    const request = input instanceof Request ? input : null;
    const url = new URL(request ? request.url : input, document.baseURI);
    const method = (options?.method || request?.method || "GET").toUpperCase();
    if (method !== "POST" || url.origin !== location.origin || !url.pathname.startsWith(target)
        || !playRoutes.has(url.pathname.slice(target.length))) {
      return fetch(input, options);
    }
    const headers = new Headers(options?.headers || request?.headers);
    headers.set("X-Puzzary-Play-Version", board.dataset.puzzlePlayVersion);
    headers.set("X-Puzzary-Puzzle-Revision", board.dataset.puzzleRevision);
    return fetch(input, { ...options, headers }).then(response => {
      if (response.status === 409) {
        const status = board.querySelector("[data-puzzle-revision-status]");
        if (status) status.hidden = false;
      }
      return response;
    });
  };
})();
