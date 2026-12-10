(() => {
  if (!("serviceWorker" in navigator)) return;
  const status = document.querySelector("[data-offline-status]");
  const list = document.querySelector("[data-offline-list]");
  const limitInput = document.querySelector("[data-offline-limit]");
  const storage = document.querySelector("[data-offline-storage]");
  const downloadButton = document.querySelector("[data-offline-download]");
  const target = document.querySelector("[data-offline-target]");
  const unmark = document.querySelector("[data-offline-unmark]");
  let markedForAccount = false;
  const puzzleId = downloadButton?.dataset.puzzleId || document.body.dataset.offlinePuzzleId || "";

  function hydrateOfflineProgress() {
    const node = document.getElementById("puzzary-offline-progress");
    if (!node) return;
    let progress = {};
    try { progress = JSON.parse(node.textContent || "{}"); } catch (_error) { return; }
    if (progress.answers && typeof progress.answers === "object") {
      document.querySelectorAll("[data-answers]").forEach(element => { element.dataset.answers = JSON.stringify(progress.answers); });
      const maze = document.querySelector(".maze-play");
      if (maze && progress.answers.path) {
        maze.dataset.path = progress.answers.path;
        maze.dataset.completed = progress.answers.completed === "true" ? "true" : "false";
      }
    }
    if (Array.isArray(progress.found_words)) document.querySelectorAll("[data-found-words]").forEach(element => { element.dataset.foundWords = progress.found_words.join(","); });
  }
  hydrateOfflineProgress();

  function stableStringify(value) {
    if (Array.isArray(value)) return `[${value.map(stableStringify).join(",")}]`;
    if (value && typeof value === "object") return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${stableStringify(value[key])}`).join(",")}}`;
    return JSON.stringify(value);
  }

  function verificationState(progress, mode) {
    const answers = progress?.answers && typeof progress.answers === "object" ? progress.answers : {};
    const normalized = Object.fromEntries(Object.entries(answers)
      .map(([key, value]) => [String(key), String(value)])
      .filter(([_key, value]) => mode !== "filled_cells" || value === "1"));
    return {answers: normalized};
  }

  window.PuzzaryOfflineCheck = async (progress, part = "") => {
    const node = document.getElementById("puzzary-offline-verification");
    if (!node) return {available: false, correct: false, message: "This puzzle does not include an offline checker."};
    let verification = {};
    try { verification = JSON.parse(node.textContent || "{}"); } catch (_error) { return {available: false, correct: false, message: "The offline checker could not be read."}; }
    if (verification.method === "local_rules") return {available: false, correct: false, message: "Use this puzzle's local rule checker."};
    const check = part ? verification.parts?.[part] : verification;
    if (verification.method !== "solution_hash" || !check?.salt || !check?.digest || !crypto.subtle) return {available: false, correct: false, message: "This puzzle needs a connection to check."};
    const canonical = stableStringify(verificationState(progress, check.hash_mode || verification.hash_mode || "exact"));
    const bytes = new TextEncoder().encode(`${check.salt}\n${canonical}`);
    const hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))).map(value => value.toString(16).padStart(2, "0")).join("");
    const correct = hash === check.digest;
    return {
      available: true,
      correct,
      message: correct ? "Solution checks out offline. Server confirmation is pending." : "That solution is not complete or correct yet.",
    };
  };

  function setStatus(message, danger = false) {
    if (!status) return;
    status.textContent = message;
    status.classList.toggle("danger", danger);
    status.hidden = !message;
  }

  async function worker() {
    const registration = await navigator.serviceWorker.ready;
    return navigator.serviceWorker.controller || registration.active;
  }

  async function request(type, data = {}) {
    const target = await worker();
    if (!target) throw new Error("Offline support is not ready yet. Refresh and try again.");
    return new Promise((resolve, reject) => {
      const channel = new MessageChannel();
      const timer = window.setTimeout(() => reject(new Error("The offline request timed out.")), 30000);
      channel.port1.onmessage = event => {
        window.clearTimeout(timer);
        event.data?.ok ? resolve(event.data.value) : reject(new Error(event.data?.error || "Offline request failed."));
      };
      target.postMessage({type, ...data}, [channel.port2]);
    });
  }

  const limit = () => Math.max(1, Math.min(Number(localStorage.getItem("puzzary-offline-limit")) || 20, 100));

  async function updateStorage() {
    if (!storage || !navigator.storage?.estimate) return;
    const estimate = await navigator.storage.estimate();
    const used = Number(estimate.usage || 0) / 1024 / 1024;
    const quota = Number(estimate.quota || 0) / 1024 / 1024;
    storage.textContent = quota ? `${used.toFixed(1)} MB of ${quota.toFixed(0)} MB browser storage used. Browsers may evict downloads when space is low.` : `${used.toFixed(1)} MB browser storage used.`;
  }

  function conflictActions(item) {
    if (!item.conflict) return "";
    const message = item.conflict.detail?.message || "Progress also changed on the server.";
    if (item.conflict.detail?.conflict === "puzzle_updated") return `<div class="notice danger"><p>${escapeHtml(message)}</p><button type="button" class="ghost-button compact-button" data-conflict="server" data-id="${escapeHtml(item.puzzleId)}">Remove old download</button></div>`;
    return `<div class="notice danger"><p>${escapeHtml(message)}</p><div class="action-row"><button type="button" class="ghost-button compact-button" data-conflict="server" data-id="${escapeHtml(item.puzzleId)}">Use server progress</button><button type="button" class="danger-button compact-button" data-conflict="device" data-id="${escapeHtml(item.puzzleId)}">Keep this device's progress</button></div></div>`;
  }

  function escapeHtml(value) {
    const node = document.createElement("span");
    node.textContent = String(value || "");
    return node.innerHTML;
  }

  function renderDownloadButton() {
    if (!downloadButton) return;
    const downloaded = downloadButton.dataset.downloaded === "true";
    downloadButton.textContent = target?.value === "account"
      ? (markedForAccount ? "Download on this device" : "Mark for all devices")
      : (downloaded ? "Remove offline download" : "Available offline");
    if (unmark) unmark.hidden = !markedForAccount;
  }

  async function render() {
    const items = await request("LIST_OFFLINE_PUZZLES");
    if (downloadButton) {
      const downloaded = items.some(item => item.puzzleId === puzzleId);
      downloadButton.dataset.downloaded = String(downloaded);
      renderDownloadButton();
    }
    if (list) {
      list.innerHTML = items.length ? items.map(item => `<article class="row offline-puzzle-row"><span><a href="${escapeHtml(item.canonicalUrl)}"><strong>${escapeHtml(item.title)}</strong></a><small>${escapeHtml(item.puzzleType.replaceAll("_", " "))} · saved ${new Date(item.downloadedAt).toLocaleString()}${item.pending ? " · sync pending" : ""}</small></span><button type="button" class="ghost-button compact-button" data-remove-offline="${escapeHtml(item.puzzleId)}">Remove</button>${conflictActions(item)}</article>`).join("") : "<p class=\"muted\">No puzzles are saved on this device.</p>";
    }
    await updateStorage();
    return items;
  }

  target?.addEventListener("change", renderDownloadButton);
  function connectSettings() {
    window.PuzzaryDownloads?.subscribe((_view, account) => {
      markedForAccount = !!account?.pins.includes(puzzleId);
      renderDownloadButton();
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", connectSettings);
  else connectSettings();

  unmark?.addEventListener("click", async () => {
    unmark.disabled = true;
    try {
      await window.PuzzaryDownloads.mark(puzzleId, "account", false);
      setStatus("Account request removed. Saved copies remain on each device.");
    } catch (error) { setStatus(error.message, true); }
    finally { unmark.disabled = false; }
  });

  downloadButton?.addEventListener("click", async () => {
    downloadButton.disabled = true;
    try {
      if (target?.value === "account") {
        await window.PuzzaryDownloads.mark(puzzleId, "account");
        setStatus("Requested for this account. Each device downloads when it can sync.");
      } else if (downloadButton.dataset.downloaded === "true") {
        window.PuzzaryDownloads?.removed(puzzleId);
        await request("REMOVE_OFFLINE_PUZZLE", {puzzleId});
        setStatus("Offline download removed.");
      } else {
        await request("DOWNLOAD_OFFLINE_PUZZLE", {puzzleId, limit: limit()});
        await window.PuzzaryDownloads?.mark(puzzleId, "device");
        setStatus("Puzzle is ready offline. Progress will sync after reconnecting.");
      }
      await render();
    } catch (error) { setStatus(error.message, true); }
    finally { downloadButton.disabled = false; }
  });

  list?.addEventListener("click", async event => {
    const remove = event.target.closest("[data-remove-offline]");
    const conflict = event.target.closest("[data-conflict]");
    try {
      if (remove) {
        const id = remove.dataset.removeOffline;
        window.PuzzaryDownloads?.removed(id);
        await request("REMOVE_OFFLINE_PUZZLE", {puzzleId: id});
        setStatus("Offline download removed from this device.");
      }
      if (conflict) { await request("RESOLVE_OFFLINE_CONFLICT", {puzzleId: conflict.dataset.id, choice: conflict.dataset.conflict}); setStatus(conflict.dataset.conflict === "server" ? "Server progress kept." : "This device's progress synchronized."); }
      if (remove || conflict) await render();
    } catch (error) { setStatus(error.message, true); }
  });

  limitInput?.addEventListener("change", () => {
    const value = Math.max(1, Math.min(Number(limitInput.value) || 20, 100));
    limitInput.value = String(value);
    localStorage.setItem("puzzary-offline-limit", String(value));
    setStatus(`Offline puzzle limit set to ${value}.`);
    window.PuzzaryDownloads?.retry();
  });
  if (limitInput) limitInput.value = String(limit());

  document.querySelector("[data-offline-sync]")?.addEventListener("click", async event => {
    event.currentTarget.disabled = true;
    try {
      await request("SYNC_OFFLINE_PROGRESS");
      await window.PuzzaryDownloads?.retry();
      setStatus("Offline progress sync finished.");
      await render();
    }
    catch (error) { setStatus(error.message, true); }
    finally { event.currentTarget.disabled = false; }
  });

  navigator.serviceWorker.addEventListener("message", event => {
    const messages = {OFFLINE_PROGRESS_QUEUED: "Progress saved on this device. Server confirmation is pending.", OFFLINE_SYNCED: "Offline progress synchronized.", OFFLINE_CONFLICT: "Progress changed elsewhere. Review the conflict in Offline puzzles.", OFFLINE_REMOVED: event.data?.detail || "The offline copy was removed because access changed."};
    if (messages[event.data?.type]) { setStatus(messages[event.data.type], event.data.type === "OFFLINE_CONFLICT" || event.data.type === "OFFLINE_REMOVED"); render().catch(() => {}); }
  });

  window.addEventListener("puzzary-offline-download-changed", () => render().catch(() => {}));
  render().catch(error => setStatus(error.message, true));
})();
