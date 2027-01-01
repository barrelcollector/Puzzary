(() => {
  const panel = document.getElementById('group-solve');
  if (!panel) return;
  const id = panel.dataset.group;
  const liveDemo = panel.dataset.demoLive === 'true';
  const status = panel.querySelector('#group-status');
  let adapter, snapshot, baseline = {}, busy = false, ready = false, focus = '', lastCompleted = false, notice = '';
  let renderedState = '', renderedRevision = -1, mutation = 0;
  let pendingState = null, stateGeneration = 0, groupSaveTimer = null, lastPoll = 0;
  let moving = false, navigating = false;
  function followPuzzle(data) {
    if (snapshot && data.revision < snapshot.revision) return false;
    if (data.puzzle_id === panel.dataset.puzzle) return false;
    if (!navigating) {
      navigating = true; ready = false; block(true); presenceSocket?.close();
      status.textContent = 'The host moved the group. Opening the next puzzle...';
      location.replace(data.url);
    }
    return true;
  }
  function receiveState(data) {
    if (followPuzzle(data)) return;
    stateGeneration++;
    if (!pendingState || data.revision >= pendingState.revision) pendingState = data;
    flushState();
  }
  function flushState() {
    if (!pendingState || !adapter || busy) return;
    if (!isReadOnly(pendingState) && pendingState.puzzle_epoch === snapshot?.puzzle_epoch && Object.keys(diff(adapter.read(),baseline)).length) return;
    const data = pendingState; pendingState = null; show(data);
  }
  const memberNodes = new Map();
  const board = document.querySelector('.puzzle-layout > .panel');
  async function api(url, body) {
    const response = await fetch(url, body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(typeof data.detail === 'string' ? data.detail : data.detail?.message || 'Group request failed');
      error.status = response.status; throw error;
    }
    return data;
  }
  function isReadOnly(data) { return !!(data?.closed || data?.edits_paused || data?.role === 'spectator'); }
  function options(form) { return {participant_limit:Number(form.elements.participant_limit.value), approval_required:form.elements.approval_required.checked, allow_guests:!!form.elements.allow_guests?.checked,
    password:form.elements.password?.value || '', remove_password:!!form.elements.remove_password?.checked, public_lobby:!!form.elements.public_lobby?.checked,
    allow_spectators:form.elements.allow_spectators?.checked,
    join_locked:!!form.elements.join_locked?.checked, edits_paused:!!form.elements.edits_paused?.checked,
    moderator_undo:!!form.elements.moderator_undo?.checked,
    puzzle_options:Object.fromEntries([...form.querySelectorAll('[data-group-option]')].map(input => [input.dataset.groupOption,input.value]))}; }
  for (const [selector, url, body] of [
    ['#group-create', `/api/puzzles/${panel.dataset.puzzle}/groups`, options],
    ['#group-join', '/api/groups/join', form => ({code:form.elements.code.value.trim(),spectator:form.elements.spectator.checked})]
  ]) panel.querySelector(selector)?.addEventListener('submit', async event => {
    event.preventDefault();
    try { const result = await api(url, body(event.target)); location.assign(result.url); }
    catch (error) { status.textContent = error.message; }
  });
  if (!id) return;
  const overlay = document.createElement('div');
  overlay.className = 'group-presence-layer'; overlay.setAttribute('aria-hidden','true');
  document.body.append(overlay);
  const cursorNodes = new Map();
  const POINTER_SURFACE_KEY = '@puzzary-surface';
  const rootStyle = getComputedStyle(document.documentElement);
  const colors = Array.from({length:6},(_,index) => rootStyle.getPropertyValue(`--player-${index+1}`).trim())
    .map((color,index) => color || ['#197667','#b33d56','#256ca6','#7951a8','#986013','#167e8c'][index]);
  function player(userId) {
    return snapshot?.members?.find(member => member.user_id === userId) || snapshot?.contributors?.find(member => member.user_id === userId);
  }
  function playerColor(userId) { return player(userId)?.color || colors[Math.abs(userId)%colors.length]; }
  let pointer = null, pointerAt = 0, presenceMembers = [], presenceReceived = 0;
  const liveMembers = new Map(), memberReceived = new Map();
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  let presenceSocket, reconnectDelay = 1000, lastSent = '', sentAt = 0, frameAt = 0;
  let observedPointerSurface = null;
  const pointerResizeObserver = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => repositionPresence());
  function pointerSurface() {
    let value = null;
    try { value = adapter?.pointerSurface?.() || null; } catch (_) { return null; }
    const element = value instanceof Element ? value : value?.element;
    const clip = value?.clip instanceof Element ? value.clip : null;
    return element instanceof Element && board.contains(element) && (!clip || board.contains(clip)) ? {element,clip} : null;
  }
  function observePointerSurface() {
    const surface = pointerSurface()?.element || null;
    if (surface === observedPointerSurface) return;
    if (observedPointerSurface) pointerResizeObserver?.unobserve(observedPointerSurface);
    observedPointerSurface = surface;
    if (surface) pointerResizeObserver?.observe(surface);
  }
  function receivePresence(members, replace = false) {
    if (replace) { liveMembers.clear(); memberReceived.clear(); }
    for (const member of members) { liveMembers.set(member.user_id,member); memberReceived.set(member.user_id,performance.now()); }
    renderPresence([...liveMembers.values()]);
  }
  function renderPresence(members) {
    presenceMembers = members; presenceReceived = performance.now();
    const bounds = board.getBoundingClientRect();
    const cells = new Map([...board.querySelectorAll('[data-key]')].map(cell => [cell.dataset.key,cell]));
    const active = new Set();
    if (!snapshot?.closed && !document.hidden) for (const member of members) {
      const value = member.presence || {};
      if (member.role === 'spectator' || player(member.user_id)?.role === 'spectator' ||
          member.user_id === snapshot?.user_id || member.status !== 'active' || !member.online || !value.updated_at || performance.now()-(memberReceived.get(member.user_id) || 0) > 4000) continue;
      active.add(member.user_id);
      let nodes = cursorNodes.get(member.user_id);
      if (!nodes) {
        const cursor = document.createElement('div'); cursor.className = 'group-player-pointer';
        cursor.dataset.user = member.user_id;
        const label = document.createElement('span'); cursor.append(label);
        const ring = document.createElement('div'); ring.className = 'group-player-focus';
        ring.dataset.user = member.user_id;
        const name = document.createElement('span'); name.className = 'group-focus-name'; ring.append(name);
        const caret = document.createElement('i'); caret.className = 'group-player-caret'; ring.append(caret);
        const entry = document.createElement('div'); entry.className = 'group-player-entry';
        overlay.append(cursor,ring,entry);
        nodes = {cursor,label,ring,name,caret,entry}; cursorNodes.set(member.user_id,nodes);
        for (const node of [cursor,ring,entry]) node.style.setProperty('--player-color',member.color || playerColor(member.user_id));
      }
      setText(nodes.label,member.name); setText(nodes.name,member.name);
      const point = value.pointer;
      const surface = point?.key === POINTER_SURFACE_KEY ? pointerSurface() : null;
      const anchor = point?.key === POINTER_SURFACE_KEY
        ? surface?.element.getBoundingClientRect()
        : point ? (cells.get(point.key)?.getBoundingClientRect() || bounds) : null;
      nodes.cursor.hidden = !anchor;
      if (anchor) {
        const x = anchor.left + point.x * anchor.width, y = anchor.top + point.y * anchor.height;
        const clip = surface?.clip?.getBoundingClientRect();
        const clipped = clip && (x < clip.left || x > clip.right || y < clip.top || y > clip.bottom);
        nodes.cursor.hidden = !!clipped;
        if (!nodes.position || nodes.cursor.dataset.visible !== 'true' || reducedMotion.matches) {
          nodes.position = {x,y}; nodes.cursor.style.transform = `translate(${x}px,${y}px)`;
        }
        nodes.target = {x,y};
        nodes.cursor.dataset.visible = 'true';
        nodes.cursor.classList.toggle('label-left',x > innerWidth-160);
      }
      else nodes.cursor.dataset.visible = 'false';
      const cell = cells.get(value.focus);
      nodes.ring.hidden = !cell;
      if (cell) {
        const rect = cell.getBoundingClientRect();
        Object.assign(nodes.ring.style,{left:`${rect.left}px`,top:`${rect.top}px`,width:`${rect.width}px`,height:`${rect.height}px`});
        const length = Math.max(1,cell.value?.length || 1);
        nodes.caret.hidden = value.caret === null || value.caret === undefined;
        nodes.caret.style.left = `${25 + Math.min(1,value.caret / length) * 50}%`;
        nodes.ring.classList.toggle('has-selection',value.selection_end > value.caret);
      }
      const rects = (value.entry || []).map(key => cells.get(key)?.getBoundingClientRect()).filter(Boolean);
      nodes.entry.hidden = !rects.length;
      if (rects.length) {
        const left = Math.min(...rects.map(r => r.left)), top = Math.min(...rects.map(r => r.top));
        Object.assign(nodes.entry.style,{left:`${left}px`,top:`${top}px`,width:`${Math.max(...rects.map(r => r.right))-left}px`,height:`${Math.max(...rects.map(r => r.bottom))-top}px`});
      }
    }
    for (const [userId,nodes] of cursorNodes) if (!active.has(userId)) {
      nodes.cursor.remove(); nodes.ring.remove(); nodes.entry.remove(); cursorNodes.delete(userId);
    }
  }
  function repositionPresence() {
    const received = presenceReceived;
    if (performance.now()-received < 4000) renderPresence(presenceMembers);
    else renderPresence([]);
    presenceReceived = received;
  }
  window.addEventListener('resize',repositionPresence);
  document.addEventListener('fullscreenchange',repositionPresence);
  document.addEventListener('scroll',repositionPresence,true);
  board.addEventListener('pointermove',event => {
    if (event.pointerType === 'touch') return;
    const surface = pointerSurface();
    if (surface) {
      const rect = surface.element.getBoundingClientRect();
      const inside = rect.width > 0 && rect.height > 0 && event.clientX >= rect.left && event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom;
      pointer = inside ? {key:POINTER_SURFACE_KEY,x:Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width)),y:Math.max(0,Math.min(1,(event.clientY-rect.top)/rect.height))} : null;
      pointerAt = performance.now();
      return;
    }
    const cell = event.target.closest('[data-key]');
    const rect = (cell || board).getBoundingClientRect();
    pointer = {key:cell?.dataset.key || '',x:Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width)),y:Math.max(0,Math.min(1,(event.clientY-rect.top)/rect.height))};
    pointerAt = performance.now();
  });
  board.addEventListener('pointerleave',() => { pointer = null; });
  board.addEventListener('pointerdown',event => {
    if (event.pointerType === 'touch') { pointer = null; focus = event.target.closest('[data-key]')?.dataset.key || ''; }
  });
  window.addEventListener('blur',() => { pointer = null; focus = ''; });
  document.addEventListener('visibilitychange',() => { if (document.hidden) { pointer = null; focus = ''; renderPresence([]); } });
  function presenceBody() {
    if (snapshot?.role === 'spectator') return {};
    const element = document.activeElement;
    if (performance.now()-pointerAt >= 4000) pointer = null;
    const focused = board.contains(element) ? element.closest('[data-key]') : null;
    if (document.hidden || !document.hasFocus()) focus = '';
    else if (focused) focus = focused.dataset.key;
    return document.hidden || !document.hasFocus() ? {} : {
      pointer,
      focus, caret: focused?.selectionStart ?? null, selection_end: focused?.selectionEnd ?? null,
      entry: adapter?.presence?.().entry || []
    };
  }
  function sendPresence(timestamp = performance.now()) {
    if (presenceSocket?.readyState !== WebSocket.OPEN || !ready || snapshot?.closed || timestamp-sentAt < 33) return;
    const encoded = JSON.stringify(presenceBody());
    if (encoded === lastSent && timestamp-sentAt < 1000) return;
    if (presenceSocket.bufferedAmount > 12000) return;
    presenceSocket.send(encoded); sentAt = timestamp; lastSent = encoded;
  }
  function animatePresence(timestamp) {
    const delta = Math.min(50,timestamp-(frameAt || timestamp)); frameAt = timestamp;
    sendPresence(timestamp);
    for (const nodes of cursorNodes.values()) {
      if (nodes.cursor.hidden || !nodes.target) continue;
      const amount = reducedMotion.matches ? 1 : 1-Math.exp(-delta/22);
      nodes.position.x += (nodes.target.x-nodes.position.x)*amount;
      nodes.position.y += (nodes.target.y-nodes.position.y)*amount;
      nodes.cursor.style.transform = `translate(${nodes.position.x}px,${nodes.position.y}px)`;
    }
    requestAnimationFrame(animatePresence);
  }
  let presenceTimer, reconnectTimer;
  function connectPresence() {
    if (!ready || snapshot?.closed) return;
    if (presenceSocket && presenceSocket.readyState <= WebSocket.OPEN) return;
    clearTimeout(reconnectTimer);
    const url = new URL(`/api/groups/${id}/presence/ws`,location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(url.href); presenceSocket = socket;
    socket.addEventListener('open',() => {
      reconnectDelay = 1000; lastSent = ''; sentAt = 0;
      overlay.dataset.transport = 'websocket'; sendPresence();
    });
    socket.addEventListener('message',event => {
      try {
        const data = JSON.parse(event.data);
        if (['ready','presence'].includes(data.type)) receivePresence(data.members,data.type === 'ready');
        if (data.snapshot && ['ready','state'].includes(data.type)) receiveState(data.snapshot);
      } catch (_) {}
    });
    socket.addEventListener('close',event => {
      if (presenceSocket !== socket) return;
      overlay.dataset.transport = 'polling';
      if (event.code !== 1008 && ready && !snapshot?.closed) {
        reconnectTimer = setTimeout(connectPresence,reconnectDelay);
        reconnectDelay = Math.min(15000,reconnectDelay*2);
      }
    });
    socket.addEventListener('error',() => socket.close());
  }
  function schedulePresence(delay) {
    clearTimeout(presenceTimer);
    if (ready) presenceTimer = setTimeout(presencePoll, delay);
  }
  async function presencePoll() {
    if (!ready || snapshot?.closed) { presenceSocket?.close(); renderPresence([]); return; }
    if (document.hidden) { schedulePresence(3000); return; }
    if (presenceSocket?.readyState === WebSocket.OPEN) {
      sendPresence(); repositionPresence(); schedulePresence(1000); return;
    }
    overlay.dataset.transport = 'polling';
    try {
      const data = await api(`/api/groups/${id}/presence`,presenceBody());
      if (presenceSocket?.readyState !== WebSocket.OPEN) receivePresence(data.members,true);
    } catch (error) {
      if ([401,403,409].includes(error.status)) { renderPresence([]); return; }
      if (performance.now()-presenceReceived > 4000) renderPresence([]);
    }
    schedulePresence(pointer ? 250 : 1000);
  }
  window.addEventListener('pagehide',() => {
    ready = false;
    clearTimeout(pollTimer);
    clearTimeout(presenceTimer);
    clearTimeout(reconnectTimer);
    const socket = presenceSocket;
    presenceSocket = null;
    socket?.close();
  });
  window.addEventListener('pageshow',event => {
    if (event.persisted) { ready = true; connectPresence(); presencePoll(); poll(); }
  });
  function setText(element, value) { if (element.textContent !== value) element.textContent = value; }
  function message(value) { setText(panel.querySelector('#group-message'),value); }
  const inviteUrl = new URL(`/groups/${id}`,location.origin);
  panel.querySelector('#group-invite-url').value = inviteUrl.href;
  function applyState(state) {
    if (!adapter) return;
    const encoded = JSON.stringify([state,snapshot?.context,snapshot?.closed]);
    const revision = snapshot?.revision ?? -1;
    if (encoded === renderedState && renderedRevision === revision && !Object.keys(diff(adapter.read(),baseline)).length) return;
    adapter.apply(state,snapshot); renderedState = encoded; renderedRevision = revision;
  }
  function block(disabled, allowViewing = false) {
    let handlesView = false;
    if (typeof adapter?.setReadOnly === 'function') {
      try {
        adapter.setReadOnly(disabled);
        handlesView = allowViewing;
      } catch (_) { /* Keep Core's read-only board lock if the module cannot apply its own. */ }
    }
    board.classList.toggle('group-blocked', disabled && !handlesView);
    board.classList.toggle('group-spectator-view', allowViewing);
    board.inert = disabled && !handlesView;
    document.getElementById('reveal-solution')?.toggleAttribute('disabled', disabled);
    panel.querySelector('#group-check').disabled = disabled;
    panel.querySelector('#group-hint').disabled = disabled;
  }
  block(true);
  function diff(a, b) {
    return Object.fromEntries([...new Set([...Object.keys(a), ...Object.keys(b)])]
      .filter(k => (a[k] || '') !== (b[k] || '')).map(k => [k, a[k] || '']));
  }
  const historyList = panel.querySelector('#group-history-list');
  const historyPlayer = panel.querySelector('#group-history-player');
  const historyKind = panel.querySelector('#group-history-kind');
  const historyTypes = {
    patch:'Edit', check:'Check', check_entry:'Check entry', hint:'Hint', clue:'Clue',
    reveal:'Reveal', reveal_entry:'Reveal entry', reveal_cell:'Open cell', flag:'Flag',
    reset:'Reset', moderation:'Moderation', undo:'Undo', redo:'Redo'
  };
  let historyKey = '';
  function updateHistoryFilter(select, entries, label) {
    const current = select.value;
    select.replaceChildren(new Option(label, ''));
    for (const [value, text] of entries) select.add(new Option(text, value));
    select.value = entries.has(current) ? current : '';
  }
  function showHistory(actions, force = false) {
    if (!historyList) return;
    const key = JSON.stringify(actions);
    if (!force && key === historyKey) return;
    if (key !== historyKey) {
      updateHistoryFilter(historyPlayer, new Map(actions.map(action => [String(action.user_id), action.name])), 'All players');
      updateHistoryFilter(historyKind, new Map(actions.map(action => [action.kind, historyTypes[action.kind] || 'Action'])), 'All action types');
      historyKey = key;
    }
    const focused = historyList.contains(document.activeElement)
      ? document.activeElement.closest('[data-history-revision]')?.dataset.historyRevision : '';
    historyList.replaceChildren();
    const filtered = actions.filter(action =>
      (!historyPlayer.value || String(action.user_id) === historyPlayer.value)
      && (!historyKind.value || action.kind === historyKind.value));
    for (const action of filtered) {
      const item = document.createElement('li');
      item.dataset.historyRevision = action.revision;
      item.tabIndex = -1;
      if (action.color) item.style.setProperty('--player-color', action.color);
      const name = document.createElement('strong');
      name.textContent = action.marker ? `${action.name} · Player ${action.marker}` : action.name;
      const description = document.createElement('div');
      description.textContent = action.label;
      if (action.completion_change) {
        description.textContent += action.completion_change === 'completed' ? ' · Puzzle completed' : ' · Puzzle reopened';
      }
      const time = document.createElement('time');
      time.dateTime = action.at;
      time.textContent = new Date(action.at).toLocaleString();
      item.append(name, description, time);
      if (action.unavailable) {
        const reason = document.createElement('small');
        reason.textContent = action.unavailable;
        item.append(reason);
      } else {
        const button = document.createElement('button');
        const label = action.correction === 'redo' ? 'Redo' : 'Undo';
        button.type = 'button';
        button.className = 'ghost-button';
        button.textContent = label;
        button.setAttribute('aria-label', `${label} ${action.name}’s move: ${action.label}`);
        button.addEventListener('click', async () => {
          if (await send(action.correction, '', action.revision)) message(`${label} applied to the shared puzzle.`);
        });
        item.append(button);
      }
      historyList.append(item);
      if (item.dataset.historyRevision === focused) item.focus({preventScroll:true});
    }
    const empty = panel.querySelector('#group-history-empty');
    empty.hidden = filtered.length > 0;
    empty.textContent = actions.length ? 'No actions match these filters.' : 'No shared actions yet.';
  }
  for (const filter of [historyPlayer, historyKind]) {
    filter?.addEventListener('change', () => showHistory(snapshot?.history || [], true));
  }
  const teamsPanel = panel.querySelector('#group-teams');
  const teamManager = panel.querySelector('#group-team-manager');
  const teamEditors = panel.querySelector('#group-team-editors');
  const assignTeam = panel.querySelector('#group-team-assign');
  let teamEditorKey = '', teamRosterKey = '';

  function teamLabel(node, team) {
    node.replaceChildren();
    if (team?.color) {
      const swatch = document.createElement('span');
      swatch.className = 'group-team-swatch';
      swatch.style.backgroundColor = team.color;
      swatch.setAttribute('aria-hidden', 'true');
      node.append(swatch);
    }
    node.append(document.createTextNode(team?.name || 'Unassigned'));
  }
  function teamField(form, name, label, value, attributes) {
    const wrapper = document.createElement('label');
    const input = document.createElement('input');
    input.name = name;
    for (const [key, setting] of Object.entries(attributes)) input.setAttribute(key, setting);
    input.value = value ?? '';
    wrapper.append(label, input);
    form.append(wrapper);
  }
  function teamButton(form, label, action) {
    const button = document.createElement('button');
    button.type = 'submit';
    button.textContent = label;
    button.value = action;
    form.append(button);
  }
  function replaceTeamOptions(select, options) {
    const previous = select.value;
    select.replaceChildren(...options.map(([id, label]) => new Option(label, id)));
    if (options.some(([id]) => id === previous)) select.value = previous;
  }
  function showTeams(data, roster, teams) {
    teamsPanel.hidden = !teams.length && !data.can_moderate;
    teamManager.hidden = !data.can_moderate || data.closed;
    const editorKey = JSON.stringify(teams.map(({id, name, capacity, color}) => [id, name, capacity, color]));
    if (editorKey !== teamEditorKey) {
      teamEditorKey = editorKey;
      teamEditors.replaceChildren(...teams.map(team => {
        const form = document.createElement('form');
        form.dataset.teamAction = 'update';
        form.dataset.teamId = team.id;
        teamField(form, 'name', 'Team name', team.name, {required: '', maxlength: '40'});
        teamField(form, 'capacity', 'Player capacity', team.capacity, {type:'number', min:'1', max:'50', placeholder:'Any'});
        teamField(form, 'color', 'Team color', team.color, {pattern:'#[a-fA-F0-9]{6}', placeholder:'#336699'});
        teamButton(form, 'Save team', 'update');
        teamButton(form, 'Remove team', 'remove');
        form.lastElementChild.formNoValidate = true;
        form.lastElementChild.setAttribute('aria-label', 'Remove ' + team.name);
        return form;
      }));
    }
    const players = roster.filter(member => member.status === 'active' && member.role === 'player');
    const rosterKey = JSON.stringify([teams, players.map(m => [m.user_id, m.name, m.team_id])]);
    if (teamRosterKey === rosterKey) return;
    teamRosterKey = rosterKey;
    const summary = panel.querySelector('#group-team-summary');
    summary.replaceChildren(...teams.map(team => {
      const row = document.createElement('li');
      teamLabel(row, team);
      const count = team.participant_ids.length;
      row.append(team.capacity === null ? ' · ' + count + ' players' : ' · ' + count + ' / ' + team.capacity + ' players');
      return row;
    }));
    replaceTeamOptions(assignTeam.elements.participant_id, players.map(m => [String(m.user_id), m.name]));
    replaceTeamOptions(assignTeam.elements.team_id, [['','Unassigned'], ...teams.map(t => [t.id,t.name])]);
    assignTeam.hidden = !players.length || !teams.length;
    panel.querySelector('#group-team-balance').hidden = teams.length < 2 || !players.length;
  }
  teamsPanel?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.target;
    const action = event.submitter?.value || form.dataset.teamAction;
    const body = {action};
    if (action === 'update' || action === 'remove') body.team_id = form.dataset.teamId;
    if (action === 'create' || action === 'update') {
      body.name = form.elements.name.value;
      body.capacity = form.elements.capacity.value ? Number(form.elements.capacity.value) : null;
      body.color = form.elements.color.value || null;
    }
    if (action === 'assign') {
      body.participant_id = Number(form.elements.participant_id.value);
      body.team_id = form.elements.team_id.value || null;
    }
    mutation++;
    const status = panel.querySelector('#group-team-message');
    if (event.submitter) event.submitter.disabled = true;
    try {
      show(await api('/api/groups/' + id + '/teams', body), adapter ? diff(adapter.read(),baseline) : {});
      if (action === 'create') form.reset();
      setText(status, 'Teams updated.');
    } catch (error) {
      setText(status, error.message);
    } finally {
      if (event.submitter) event.submitter.disabled = false;
    }
  });
  function show(data, preserve = {}) {
    if (followPuzzle(data)) return;
    if (snapshot && data.revision < snapshot.revision) return;
    const previousHost = snapshot?.host_id;
    const reset = snapshot && data.puzzle_epoch !== snapshot.puzzle_epoch;
    if (reset) {
      preserve = {};
      clearTimeout(groupSaveTimer); groupSaveTimer = null;
      notice = '';
      window.PuzzaryCelebrate?.reset();
    }
    if (isReadOnly(data)) {
      preserve = {};
      clearTimeout(groupSaveTimer); groupSaveTimer = null;
    }
    snapshot = data;
    if (previousHost !== undefined && previousHost !== data.host_id) {
      const nextHost = data.members.find(member => member.user_id === data.host_id);
      message(nextHost ? `${nextHost.name} is now the Group Solve host.` : 'The Group Solve session ended because no eligible host remained.');
    }
    panel.dataset.revision = data.revision;
    baseline = adapter?.scope ? adapter.scope(data.state.answers || {},data) : {...data.state.answers};
    const merged = {...data.state.answers};
    for (const [k,v] of Object.entries(preserve)) { if (v) merged[k] = v; else delete merged[k]; }
    applyState({...data.state, answers:merged});
    const settingsForm = panel.querySelector('#group-settings');
    const modeOptions = {maze_mode:data.state.maze_group?.mode, rally_legs:data.state.maze_group?.rally_legs};
    const settingsKey = JSON.stringify(modeOptions);
    if (settingsForm.dataset.puzzleOptions !== settingsKey) {
      settingsForm.dataset.puzzleOptions = settingsKey;
      settingsForm.querySelectorAll('[data-group-option]').forEach(input => {
        if (modeOptions[input.dataset.groupOption] !== undefined) input.value = modeOptions[input.dataset.groupOption];
      });
    }
    block(isReadOnly(data), data.role === 'spectator' && !data.closed);
    if (liveDemo) {
      const restart = board.querySelector('.minesweeper-restart');
      if (restart) restart.disabled = isReadOnly(data) || !['won', 'lost'].includes(data.state.status);
    }
    if (data.closed) renderPresence([]);
    setText(panel.querySelector('#group-code'),data.code);
    let summary = data.closed ? 'Session closed. Shared progress is preserved.' :
      data.role === 'spectator' ? `Spectator mode. ${data.found_count} of ${data.expected_count} filled.` :
      data.edits_paused ? 'Shared edits are paused by the host.' :
      data.completed ? 'Group puzzle complete.' : `${data.found_count} of ${data.expected_count} filled. Shared progress.`;
    if (notice) summary = `${notice} ${summary}`;
    setText(status,summary);
    const playerLimit = data.participant_limit || data.server_limit;
    setText(panel.querySelector('#group-roster-counts'), `${data.player_count} / ${playerLimit} players · ${data.spectator_count} ${data.spectator_count === 1 ? 'spectator' : 'spectators'}`);
    if (ready && data.role !== 'spectator' && data.completed && !lastCompleted) window.PuzzaryCelebrate?.complete();
    if (lastCompleted && !data.completed) window.PuzzaryCelebrate?.reset();
    lastCompleted = data.completed;
    const host = data.can_moderate;
    panel.querySelector('#group-host').hidden = !host;
    const guestOption = panel.querySelector('#group-guests-option');
    if (guestOption) guestOption.hidden = !data.can_allow_guests;
    const publicLobby = panel.querySelector('#group-settings [name=public_lobby]');
    if (publicLobby) publicLobby.checked = data.public_lobby;
    const spectators = settingsForm.elements.allow_spectators;
    if (spectators && settingsForm.dataset.spectators !== String(data.allow_spectators)) {
      settingsForm.dataset.spectators = String(data.allow_spectators);
      spectators.checked = data.allow_spectators;
    }
    const joinLocked = panel.querySelector('#group-settings [name=join_locked]');
    if (joinLocked) joinLocked.checked = data.join_locked;
    const editsPaused = panel.querySelector('#group-settings [name=edits_paused]');
    if (editsPaused) editsPaused.checked = data.edits_paused;
    const moderatorUndo = settingsForm.elements.moderator_undo;
    if (moderatorUndo) moderatorUndo.checked = data.moderator_undo;
    showHistory(data.history || []);
    setText(panel.querySelector('#group-password-status'),data.password_protected ? 'Session password protection is enabled.' : 'Session password protection is disabled.');
    const list = panel.querySelector('#group-members');
    const visible = data.members.filter(m => ['active','pending'].includes(m.status));
    const teams = data.teams || [];
    const teamsById = new Map(teams.map(team => [team.id, team]));
    showTeams(data, visible, teams);
    for (const [userId,item] of memberNodes) {
      if (!visible.some(m => m.user_id === userId)) { item.remove(); memberNodes.delete(userId); }
    }
    for (const member of visible) {
      let item = memberNodes.get(member.user_id);
      if (!item) {
        item = document.createElement('span'); item.className = 'group-member';
        item.dataset.player = member.user_id;
        const team = document.createElement('span'); team.className = 'group-team-name';
        item.append(document.createElement('span'),team,document.createElement('span'));
        memberNodes.set(member.user_id,item); list.append(item);
      }
      const identity = member.user_id === data.host_id ? 'host' : member.role === 'spectator' ? 'spectator' : member.guest ? 'guest' : 'player';
      setText(item.firstElementChild,`${member.name} (${identity}) - ${member.status === 'pending' ? 'awaiting approval' : member.online ? 'online' : 'away'}`);
      const team = teamsById.get(member.team_id);
      const label = item.children[1];
      label.hidden = !teams.length || member.role === 'spectator' || member.status !== 'active';
      const teamKey = JSON.stringify([team?.id, team?.name, team?.color]);
      if (label.dataset.teamKey !== teamKey) {
        label.dataset.teamKey = teamKey;
        teamLabel(label, team);
      }
      item.classList.toggle('current-turn',adapter?.activePlayer?.(data) === member.user_id);
      const canTransfer = data.can_transfer_host && data.host_transfer_candidates.includes(member.user_id)
        && member.user_id !== data.host_id && member.status === 'active' && member.online;
      const actions = `${host}:${data.closed}:${member.status}:${member.role}:${member.online}:${canTransfer}:${data.allow_spectators}:${data.player_count >= playerLimit}:${data.spectator_count >= data.spectator_capacity}`;
      if (item.dataset.actions === actions) continue;
      item.dataset.actions = actions;
      const controls = item.lastElementChild; controls.replaceChildren();
      if (canTransfer && !data.closed) {
        const transfer = document.createElement('button'); transfer.type = 'button'; transfer.textContent = 'Transfer host';
        transfer.className = 'ghost-button'; transfer.setAttribute('aria-label',`Transfer host to ${member.name}`);
        transfer.addEventListener('click',async () => {
          if (!confirm(`Transfer host control to ${member.name}? You will remain in the session as a participant.`)) return;
          mutation++;
          try {
            show(await api(`/api/groups/${id}/host`,{user_id:member.user_id}), adapter ? diff(adapter.read(),baseline) : {});
            message(`Host control transferred to ${member.name}.`);
          } catch(error) { message(error.message); }
        });
        controls.append(transfer);
      }
      item.style.setProperty('--player-color',member.color);
      if (host && member.user_id !== data.host_id && !data.closed) {
        const actions = member.status === 'pending' ? ['approve','remove'] : [member.role === 'spectator' ? 'player' : 'spectator','kick','remove'];
        for (const action of actions) {
          if (action === 'spectator' && !data.allow_spectators) continue;
          const button = document.createElement('button'); button.type = 'button';
          const destination = action === 'approve' ? member.role : action;
          button.disabled = destination === 'player' ? data.player_count >= playerLimit :
            destination === 'spectator' && (!data.allow_spectators || data.spectator_count >= data.spectator_capacity);
          button.textContent = action === 'approve' ? 'Approve' : action === 'player' ? 'Make player' : action === 'spectator' ? 'Make spectator' : action === 'kick' ? 'Kick' : 'Block rejoin';
          button.addEventListener('click',async () => {
            mutation++;
            try { show(await api(`/api/groups/${id}/members`,{user_id:member.user_id,action}), adapter ? diff(adapter.read(),baseline) : {}); }
            catch(error) { message(error.message); }
          }); controls.append(button);
        }
      }
    }
    const contributionList = panel.querySelector('#group-contribution-list');
    contributionList.replaceChildren();
    for (const contributor of data.contributors || []) {
      const item = document.createElement('div'); item.className = 'group-contributor'; item.setAttribute('role','listitem');
      item.style.setProperty('--player-color',contributor.color);
      const marker = document.createElement('span'); marker.className = 'group-contributor-marker'; marker.textContent = contributor.marker;
      marker.setAttribute('aria-label',`Player marker ${contributor.marker}`);
      const name = document.createElement('strong'); name.textContent = contributor.name;
      const facts = [];
      if (contributor.current) facts.push(`${contributor.current} current`);
      if (contributor.edits) facts.push(`${contributor.edits} changes`);
      if (contributor.found_words) facts.push(`${contributor.found_words} words found`);
      if (contributor.completed_entries) facts.push(`${contributor.completed_entries} entries completed`);
      if (contributor.hints) facts.push(`${contributor.hints} hints`);
      if (contributor.reveals) facts.push(`${contributor.reveals} reveals`);
      if (contributor.checks) facts.push(`${contributor.checks} checks`);
      if (contributor.clues) facts.push(`${contributor.clues} clues`);
      if (!facts.length && contributor.actions) facts.push(`${contributor.actions} actions`);
      const details = document.createElement('small'); details.textContent = facts.join(', ');
      item.setAttribute('aria-label',`${contributor.name}: ${details.textContent || 'contributed'}`);
      item.append(marker,name,details); contributionList.append(item);
    }
    panel.querySelector('#group-contribution-empty').hidden = !!data.contributors?.length;
    const cells = board.querySelectorAll('[data-key]');
    cells.forEach(cell => {
      const key = cell.dataset.key;
      const contributor = data.recent.find(a => a.keys.includes(key));
      const owner = data.state._attribution?.owners?.[key] || data.state._attribution?.owners?.[String(cell.dataset.row)];
      const ownerPlayer = owner && player(owner.user_id);
      cell.classList.toggle('group-recent',!!contributor && contributor.user_id !== data.user_id && contributor.revision > data.revision-3);
      cell.classList.toggle('group-owned',!!ownerPlayer);
      if (ownerPlayer) cell.style.setProperty('--player-color',ownerPlayer.color);
      else cell.style.removeProperty('--player-color');
      cell.classList.toggle('group-focus',data.members.some(m => m.user_id !== data.user_id && m.status === 'active' && m.online && m.focus === key));
      if (cell.dataset.groupBaseTitle === undefined) cell.dataset.groupBaseTitle = cell.title || '';
      const title = ownerPlayer ? `${cell.dataset.groupBaseTitle}${cell.dataset.groupBaseTitle ? '. ' : ''}${owner.kind === 'reveal' || owner.kind === 'reveal_entry' ? 'Revealed' : 'Last changed'} by ${ownerPlayer.name}` : cell.dataset.groupBaseTitle;
      if (cell.title !== title) cell.title = title;
      if (ownerPlayer) cell.setAttribute('aria-description',`${owner.kind === 'reveal' || owner.kind === 'reveal_entry' ? 'Revealed' : 'Last changed'} by ${ownerPlayer.name}, player marker ${ownerPlayer.marker}`);
      else cell.removeAttribute('aria-description');
    });
    board.querySelectorAll('[data-word]').forEach(item => {
      const owner = data.state._attribution?.owners?.[`word:${item.dataset.word}`];
      const ownerPlayer = owner && player(owner.user_id);
      item.classList.toggle('group-owned',!!ownerPlayer);
      if (ownerPlayer) {
        item.style.setProperty('--player-color',ownerPlayer.color);
        item.title = `Found by ${ownerPlayer.name}`;
        item.setAttribute('aria-description',`Found by ${ownerPlayer.name}, player marker ${ownerPlayer.marker}`);
      } else {
        item.style.removeProperty('--player-color'); item.removeAttribute('aria-description');
      }
    });
  }
  window.PuzzaryGroup = {
    register(value) {
      // Minesweeper's action-only adapter never produces cell patches.
      adapter = !value.scope && board.querySelector('.minesweeper-play') ? {...value, scope: () => ({})} : value;
      pointer = null; observePointerSurface(); renderedState = '';
      if (snapshot) show(snapshot);
      flushState();
    },
    action(kind,target='') { return send(kind,target); },
    color(userId) { return playerColor(userId); },
    save() {
      if (groupSaveTimer !== null) return;
      groupSaveTimer = setTimeout(() => { groupSaveTimer = null; send('patch'); },40);
    },
    async flush() {
      if (groupSaveTimer !== null) { clearTimeout(groupSaveTimer); groupSaveTimer = null; }
      while (busy) await new Promise(resolve => setTimeout(resolve, 20));
      return (await send('patch')) !== false;
    }
  };
  async function send(kind, target = '', targetRevision = null) {
    if (!ready || busy || moving || snapshot?.closed || snapshot?.edits_paused || snapshot?.role === 'spectator' || !adapter) return;
    const before = adapter.read(), changes = diff(before, baseline);
    if (kind !== 'patch' && Object.keys(changes).length) {
      if (!await send('patch')) return false;
      if (!Object.keys(diff(adapter.read(),baseline)).length) return send(kind,target,targetRevision);
      return;
    }
    if (kind === 'patch' && !Object.keys(changes).length) { flushState(); return; }
    busy = true;
    mutation++;
    let retryDelay = 40;
    let success = false;
    try {
      const bytes = crypto.getRandomValues(new Uint8Array(16)); bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
      const hex = [...bytes].map(b => b.toString(16).padStart(2,'0')).join('');
      const actionId = `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`;
      const data = await api(`/api/groups/${id}/actions`, {action_id:actionId,revision:snapshot.revision,puzzle_id:panel.dataset.puzzle,kind,target,target_revision:targetRevision,changes:kind === 'patch' ? changes : {}});
      notice = ''; success = true;
      show(data, diff(adapter.read(), before));
    } catch (error) {
      retryDelay = 2000;
      notice = error.message;
      if (error.status === 409 || error.status === 422) {
        try { show(await api(`/api/groups/${id}`)); } catch (_) {}
      } else if (error.status === 403) { ready = false; block(true); }
      status.textContent = error.message;
    } finally { busy = false; }
    flushState();
    if (ready && Object.keys(diff(adapter.read(),baseline)).length) setTimeout(() => send('patch'),retryDelay);
    return success;
  }
  panel.querySelector('#group-check').addEventListener('click',() => send('check'));
  panel.querySelector('#group-hint').addEventListener('click',() => send('hint'));
  document.addEventListener('click',event => {
    const button = event.target.closest('button'); if (!button) return;
    let kind = button.id === 'reveal-solution' ? 'reveal' :
      board.contains(button) && button.classList.contains('more-clue') ? 'clue' :
      board.contains(button) && button.classList.contains('reveal-entry') ? 'reveal_entry' :
      board.contains(button) && button.classList.contains('check-entry') ? 'check_entry' :
      board.contains(button) && (button.id.endsWith('-check') || button.classList.contains('takuzu-check') || button.classList.contains('nonogram-check')) ? 'check' :
      board.contains(button) && button.classList.contains('takuzu-hint') ? 'hint' : '';
    if (!kind) return;
    event.preventDefault(); event.stopImmediatePropagation(); send(kind,button.dataset.entryNumber ? `${button.dataset.entryNumber}:${button.dataset.entryDirection}` : '');
  },true);
  board.addEventListener('focusin',event => { focus = event.target.dataset.key || ''; });
  board.addEventListener('focusout',() => { focus = ''; });
  panel.querySelector('#group-copy').addEventListener('click',async () => {
    panel.querySelector('#group-invite').open = true;
    try { if (!liveDemo) await api(`/api/groups/${id}/invite`); }
    catch (error) { message(error.message); return; }
    try { await navigator.clipboard.writeText(inviteUrl.href); message('Invite link copied.'); }
    catch (_) { message('Clipboard unavailable. The invite link is shown above.'); }
  });
  panel.querySelector('#group-leave').addEventListener('click',async () => {
    if (liveDemo) { location.assign('/library'); return; }
    mutation++;
    try { await api(`/api/groups/${id}/leave`,{}); location.assign(snapshot?.is_guest ? '/login' : `/puzzles/${panel.dataset.puzzle}`); }
    catch(error) { message(error.message); }
  });
  panel.querySelector('#group-close').addEventListener('click',async () => {
    if (!confirm('Close this Group Solve for everyone?')) return;
    mutation++;
    try { show(await api(`/api/groups/${id}/close`,{})); }
    catch(error) { message(error.message); }
  });
  panel.querySelector('#group-settings').addEventListener('submit',async event => {
    event.preventDefault();
    const next = options(event.target);
    const maze = snapshot?.state.maze_group;
    if (maze && (next.puzzle_options.maze_mode !== maze.mode || Number(next.puzzle_options.rally_legs) !== maze.rally_legs)
        && !confirm('Changing maze mode or Rally legs clears the current paths. Continue?')) return;
    mutation++;
    try {
      show(await api(`/api/groups/${id}/settings`,next));
      event.target.elements.password.value = '';
      event.target.elements.remove_password.checked = false;
      message('Session settings saved.');
    }
    catch(error) { message(error.message); }
  });
  let puzzleOffset = 0, puzzleQuery = '', pickerGeneration = 0;
  const picker = panel.querySelector('#group-puzzle-picker');
  const moveForm = panel.querySelector('#group-move');
  async function loadPuzzles() {
    const generation = ++pickerGeneration;
    const resultStatus = panel.querySelector('#group-puzzle-message');
    resultStatus.textContent = 'Loading puzzles...';
    moveForm.querySelector('button').disabled = true;
    try {
      const data = await api(`/api/groups/${id}/puzzles?q=${encodeURIComponent(puzzleQuery)}&offset=${puzzleOffset}`);
      if (generation !== pickerGeneration) return;
      const select = moveForm.elements.puzzle_id; select.replaceChildren();
      for (const puzzle of data.puzzles) {
        const option = document.createElement('option'); option.value = puzzle.id;
        option.textContent = `${puzzle.title} - ${puzzle.puzzle_type} / ${puzzle.difficulty}${puzzle.password_protected ? ' / password' : ''}${puzzle.series_locked ? ' / series locked' : ''}${puzzle.visited ? ' (saved progress)' : ''}`;
        option.disabled = puzzle.id === panel.dataset.puzzle || puzzle.series_locked; select.append(option);
      }
      const first = [...select.options].find(o => !o.disabled);
      select.value = first?.value || '';
      moveForm.querySelector('button').disabled = !first || snapshot?.closed;
      panel.querySelector('#group-puzzles-previous').disabled = puzzleOffset === 0;
      panel.querySelector('#group-puzzles-next').disabled = !data.has_more;
      resultStatus.textContent = data.puzzles.length ? `${puzzleOffset+1}-${puzzleOffset+data.puzzles.length}` : 'No matching puzzles.';
    } catch (error) { resultStatus.textContent = error.message; }
  }
  picker.addEventListener('toggle',() => { if (picker.open) loadPuzzles(); });
  panel.querySelector('#group-puzzle-search').addEventListener('submit',event => {
    event.preventDefault(); puzzleQuery = event.target.elements.q.value.trim(); puzzleOffset = 0; loadPuzzles();
  });
  for (const [selector,step] of [['#group-puzzles-previous',-50],['#group-puzzles-next',50]]) {
    panel.querySelector(selector).addEventListener('click',() => { puzzleOffset += step; loadPuzzles(); });
  }
  moveForm.addEventListener('submit',async event => {
    event.preventDefault();
    if (!ready || busy || moving || snapshot?.closed || !moveForm.elements.puzzle_id.value) return;
    if (adapter && Object.keys(diff(adapter.read(),baseline)).length && !await send('patch')) return;
    if (busy || (adapter && Object.keys(diff(adapter.read(),baseline)).length)) {
      message('Wait for your edits to save before moving the group.'); return;
    }
    moving = true; mutation++; block(true); moveForm.querySelector('button').disabled = true;
    try {
      show(await api(`/api/groups/${id}/puzzle`,{puzzle_id:moveForm.elements.puzzle_id.value,revision:snapshot.revision}));
    } catch (error) { message(error.message); }
    finally { moving = false; if (!navigating) { block(snapshot?.closed || snapshot?.edits_paused || snapshot?.role === 'spectator'); moveForm.querySelector('button').disabled = !!snapshot?.closed; } }
  });
  async function connect() {
    try {
      if (panel.dataset.demoReadonly === 'true') {
        show(await api(`/api/groups/${id}`));
        panel.querySelectorAll('input, select, button, textarea').forEach((control) => {
          control.disabled = true;
        });
        status.textContent = 'Sample room · Read-only';
        return;
      }
      const choice = new URLSearchParams(location.search).get('spectator');
      const joined = liveDemo ? await api(`/api/groups/${id}`) :
        await api('/api/groups/join', {code:id, ...(choice === '1' || choice === '0' ? {spectator:choice === '1'} : {})});
      if (joined.url && !joined.pending && followPuzzle(joined)) return;
      if (joined.pending && joined.url !== location.pathname+location.search) { location.replace(joined.url); return; }
      if (joined.pending) { status.textContent = 'Waiting for host approval.'; setTimeout(connect,2000); return; }
      show(joined); ready = true;
      connectPresence(); requestAnimationFrame(animatePresence);
      presencePoll();
      const form = panel.querySelector('#group-settings');
      form.elements.participant_limit.value = joined.participant_limit;
      form.elements.approval_required.checked = joined.approval_required;
      if (form.elements.allow_guests) form.elements.allow_guests.checked = joined.allow_guests;
      poll();
    } catch(error) {
      status.textContent = error.message;
      if (!error.status || error.status >= 500) setTimeout(connect,2000);
    }
  }
  let pollTimer, polling = false;
  function schedulePoll() {
    clearTimeout(pollTimer);
    if (ready) pollTimer = setTimeout(poll, document.hidden ? 10000 : 1000);
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      clearTimeout(pollTimer);
      lastPoll = -Infinity;
      poll();
    }
  });
  async function poll() {
    if (!ready || polling) return;
    if (presenceSocket?.readyState === WebSocket.OPEN && performance.now()-lastPoll < 10000) { schedulePoll(); return; }
    if (!busy) {
      polling = true;
      lastPoll = performance.now();
      const generation = mutation, stateVersion = stateGeneration;
      try {
        const data = await api(`/api/groups/${id}?focus=${encodeURIComponent(focus)}`);
        if (followPuzzle(data)) return;
        if (busy || generation !== mutation || stateVersion !== stateGeneration || data.revision < snapshot.revision) { schedulePoll(); return; }
        if (adapter) receiveState(data);
        if (data.closed) { show(data); return; }
      } catch(error) {
        if (error.status === 401 || error.status === 403) { ready = false; block(true); status.textContent = error.message; return; }
        if (liveDemo && error.status === 404) { ready = false; block(true); status.textContent = 'This demo room expired.'; return; }
        status.textContent = 'Connection interrupted. Reconnecting; unsent edits are kept.';
      } finally { polling = false; }
    }
    schedulePoll();
  }
  connect();
})();
