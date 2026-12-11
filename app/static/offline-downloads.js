(() => {
  const scope = document.body.dataset.userScope;
  if (!scope || scope === "anonymous" || !navigator.serviceWorker || !window.isSecureContext) return;
  const key = "puzzary-offline-intent:" + scope;
  const path = "/api/offline/downloads";
  let current = null;
  let running = false;
  let rerun = false;
  let failures = new Map();
  let lastCheck = localStorage.getItem(key + ":checked");
  let view = {counts: {}, matches: [], total: 0, message: "", lastCheck};
  const listeners = new Set();

  function device() {
    try { return JSON.parse(localStorage.getItem(key) || "{}"); }
    catch (_error) { return {}; }
  }

  function saveDevice(change) {
    const next = {...device(), ...change};
    localStorage.setItem(key, JSON.stringify(next));
    publish();
    return next;
  }

  function limit() {
    return Math.max(1, Math.min(Number(localStorage.getItem("puzzary-offline-limit")) || 20, 100));
  }

  function publish(change = {}) {
    view = {...view, ...change};
    for (const listener of listeners) listener(view, current, device());
  }

  async function api(suffix = "", method = "GET", payload) {
    const headers = {"Accept": "application/json"};
    if (payload !== undefined) headers["Content-Type"] = "application/json";
    if (current?.csrf) headers["X-Puzzary-CSRF"] = current.csrf;
    const response = await fetch(path + suffix, {
      method, headers, credentials: "same-origin", cache: "no-store",
      body: payload === undefined ? undefined : JSON.stringify(payload),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = Array.isArray(result.detail) ? result.detail[0]?.msg : result.detail;
      throw new Error(detail || result.message || "Offline download settings could not be loaded.");
    }
    return result;
  }

  async function refresh() {
    const account = await api();
    if (account.user_scope !== scope) throw new Error("The signed-in account changed.");
    current = account;
    publish();
    return account;
  }

  async function workerRequest(type, data = {}) {
    const worker = navigator.serviceWorker.controller || (await navigator.serviceWorker.getRegistration())?.active;
    if (!worker) throw new Error("Offline support is starting. Try again in a moment.");
    return new Promise((resolve, reject) => {
      const channel = new MessageChannel();
      const timer = setTimeout(() => {
        channel.port1.close();
        reject(new Error("The download request timed out."));
      }, 60000);
      channel.port1.onmessage = event => {
        clearTimeout(timer);
        channel.port1.close();
        if (event.data?.ok) resolve(event.data.value);
        else reject(new Error(event.data?.error || "The offline request failed."));
      };
      worker.postMessage({type, scope, ...data}, [channel.port2]);
    });
  }

  function isOnline() {
    return navigator.onLine && localStorage.getItem("puzzary-user-scope") === scope;
  }

  async function reconcile(force = false) {
    if (!isOnline() || (!force && document.hidden)) return;
    if (running) {
      if (force) rerun = true;
      return;
    }
    running = true;
    let continueBatch = false;
    try {
      await refresh();
      // The origin can return while the browser still reports the same network.
      await workerRequest("SYNC_OFFLINE_PROGRESS").catch(() => {});
      const local = device();
      const plan = await api("/selection", "POST", {
        rules: local.rules || [], exclude: local.exclude || [], pins: local.pins || [], limit: limit(),
        preview_counts: !!document.querySelector("[data-offline-rules]"),
      });
      if (plan.user_scope !== scope || !isOnline()) return;
      lastCheck = new Date().toISOString();
      localStorage.setItem(key + ":checked", lastCheck);
      publish({...plan, lastCheck, message: ""});
      if (!plan.matches.length) {
        publish({saved: [], pending: 0});
        return;
      }
      const connection = navigator.connection;
      if (local.unmetered && connection && (connection.saveData || connection.type === "cellular"
          || ["slow-2g", "2g", "3g"].includes(connection.effectiveType))) {
        publish({message: "Automatic downloads are paused on this connection."});
        return;
      }
      const saved = new Map((await workerRequest("LIST_OFFLINE_PUZZLES")).map(item => [item.puzzleId, item]));
      publish({saved: [...saved.keys()]});
      const wanted = plan.matches.filter(item => {
        const copy = saved.get(item.id);
        return copy?.puzzleVersion !== item.version && !copy?.pending && !copy?.conflict;
      });
      const jobs = wanted.filter(item => (failures.get(item.id)?.retry || 0) <= Date.now());
      const capacity = limit() - saved.size;
      const available = jobs.filter(item => saved.has(item.id) || capacity > 0);
      let added = 0;
      let finished = 0;
      for (const item of available.slice(0, 4)) {
        if (!isOnline() || document.hidden) break;
        if (device().exclude?.includes(item.id)) continue;
        if (!saved.has(item.id) && added >= capacity) continue;
        publish({message: "Downloading " + item.title + "…"});
        try {
          const copy = await workerRequest("DOWNLOAD_OFFLINE_PUZZLE", {puzzleId: item.id, limit: limit()});
          if (!saved.has(item.id)) added += 1;
          saved.set(item.id, copy);
          finished += 1;
          failures.delete(item.id);
          window.dispatchEvent(new Event("puzzary-offline-download-changed"));
        } catch (error) {
          failures.set(item.id, {retry: Date.now() + 60000, message: error.message});
        }
      }
      const failed = wanted.find(item => failures.has(item.id));
      const deferred = available.length > 4 && (added < capacity || available.slice(4).some(item => saved.has(item.id)));
      const remaining = wanted.length - finished;
      const message = failed ? failed.title + ": " + failures.get(failed.id).message
        : (remaining > 0 && capacity <= added && wanted.some(item => !saved.has(item.id)))
          ? "Device storage limit reached. Remove a download or raise the limit."
          : "";
      publish({message, saved: [...saved.keys()], pending: Math.max(0, remaining)});
      continueBatch = deferred && !document.hidden;
    } catch (error) {
      if (force || document.querySelector("[data-offline-rules]")) publish({message: error.message});
    } finally {
      running = false;
      if (rerun || continueBatch) {
        rerun = false;
        setTimeout(() => reconcile(), 750);
      }
    }
  }

  async function mark(puzzleId, target, marked = true) {
    const local = device();
    const pins = new Set(local.pins || []);
    const exclude = new Set(local.exclude || []);
    if (target === "account") {
      await refresh();
      const result = await api("/pins", "PUT", {puzzle_ids: [puzzleId], marked});
      current = {...current, pins: result.pins};
    } else if (marked) {
      if (!pins.has(puzzleId) && pins.size >= 100) throw new Error("Unmark a device download before adding another.");
      pins.add(puzzleId);
    }
    if (marked) exclude.delete(puzzleId);
    saveDevice({pins: [...pins], exclude: [...exclude]});
    if (target === "account" && marked) reconcile(true);
  }

  function removed(puzzleId) {
    const local = device();
    const exclude = [...new Set([...(local.exclude || []), puzzleId])].slice(-1000);
    saveDevice({exclude, pins: (local.pins || []).filter(id => id !== puzzleId)});
  }

  window.PuzzaryDownloads = {
    api, device, saveDevice, refresh, mark, removed, workerRequest,
    subscribe(listener) { listeners.add(listener); listener(view, current, device()); },
    retry() { failures = new Map(); return reconcile(true); },
  };

  window.addEventListener("online", () => reconcile());
  window.addEventListener("storage", event => {
    if (event.key === key) reconcile();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) reconcile();
  });
  navigator.serviceWorker.addEventListener("controllerchange", () => setTimeout(reconcile, 200));
  setInterval(reconcile, 60000);
  setTimeout(reconcile, 300);
})();
