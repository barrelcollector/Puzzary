(() => {
  const dialog = document.getElementById("completion-reward-dialog");
  if (!dialog) return;
  const list = dialog.querySelector("[data-earned-reward-list]");
  const fetchRequest = window.fetch.bind(window);
  let running = false;
  let again = false;

  function appendReward(reward) {
    const card = document.createElement("article");
    card.className = "reward-card";
    const title = document.createElement("h3");
    title.textContent = reward.scope[0].toUpperCase() + reward.scope.slice(1) + " completed · " + reward.title;
    card.append(title);
    if (reward.message) {
      const message = document.createElement("p");
      message.textContent = reward.message;
      card.append(message);
    }
    if (reward.image_url) {
      const image = document.createElement("img");
      image.src = reward.image_url;
      image.alt = reward.alt_text;
      card.append(image);
    }
    list.append(card);
  }

  async function reveal() {
    if (document.hidden || !navigator.onLine) return;
    if (running) { again = true; return; }
    running = true;
    try {
      const response = await fetchRequest("/web/rewards/reveal", {
        method: "POST",
        body: new URLSearchParams({csrf: dialog.dataset.csrf}),
      });
      if (!response.ok) return;
      const data = await response.json();
      if (!data.rewards.length) return;
      for (const reward of data.rewards) appendReward(reward);
      if (!dialog.open) dialog.showModal();
    } catch (_error) {
      // Earned rewards are always available from the account gallery.
    } finally {
      running = false;
      if (again) { again = false; reveal(); }
    }
  }

  window.fetch = (...args) => fetchRequest(...args).then(response => {
    if (response.headers.get("X-Puzzary-Rewards-Earned") === "1" && response.url && new URL(response.url).origin === location.origin) {
      reveal();
    }
    return response;
  });
  navigator.serviceWorker?.addEventListener("message", event => {
    if (event.data?.type === "OFFLINE_SYNCED") reveal();
  });
  document.addEventListener("visibilitychange", reveal);
  window.addEventListener("online", reveal);
  dialog.addEventListener("close", () => list.replaceChildren());
  reveal();
})();
