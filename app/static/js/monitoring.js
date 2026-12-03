/* Monitoring: cluster state, node cards, coordination log, election trigger. */

(() => {
  const KIND_CLASS = {
    HEARTBEAT_TIMEOUT: 'bad',
    ELECTION_TIMEOUT: 'bad',
    LEADER_UNKNOWN: 'bad',
    REJECT: 'bad',
    COORDINATOR: 'ok',
    OK: 'ok',
    BOOT_SYNC: 'ok',
  };

  function nodeCard(node, leaderId) {
    const reachable = node.reachable;
    const badgeKind = !reachable ? 'bad' : node.node_id === leaderId ? 'ok' : '';
    const badgeText = !reachable ? 'unreachable' : node.role || 'unknown';
    const heartbeat =
      node.heartbeat_age_seconds === null || node.heartbeat_age_seconds === undefined
        ? '—'
        : formatRelative(node.heartbeat_age_seconds);

    return `<div class="card node-card">
      <div class="head">
        <span class="name">
          <span class="pulse" style="${reachable ? '' : 'background:#dc2626; animation:none'}"></span>
          ${escapeHtml(node.node_id)}${node.is_local ? ' <span class="muted small">(this node)</span>' : ''}
        </span>
        <span class="badge ${badgeKind}">${escapeHtml(badgeText)}</span>
      </div>
      <dl>
        <dt>Priority</dt><dd>${node.priority === null || node.priority === undefined ? '—' : node.priority}</dd>
        <dt>Leader</dt><dd>${escapeHtml(node.leader_id || '—')}</dd>
        <dt>Term</dt><dd>${node.term === null || node.term === undefined ? '—' : node.term}</dd>
        <dt>Last heartbeat</dt><dd>${heartbeat}</dd>
        <dt>Election</dt><dd>${escapeHtml(node.election_state || '—')}</dd>
        <dt>Requests</dt><dd>${(node.counters && node.counters.requests_handled) || 0}</dd>
        <dt>Uploads</dt><dd>${(node.counters && node.counters.uploads_handled) || 0}</dd>
      </dl>
    </div>`;
  }

  function renderLog(messages) {
    const list = document.getElementById('message-log');
    if (!messages || !messages.length) {
      list.innerHTML = '<li><span class="kind">—</span><span class="muted">No frames yet.</span></li>';
      return;
    }
    list.innerHTML = messages
      .map((message) => {
        const kindClass = KIND_CLASS[message.kind] || '';
        const when = new Date(message.at * 1000).toLocaleTimeString();
        return `<li>
          <span class="kind ${kindClass}">${escapeHtml(message.kind)}</span>
          <span>
            <strong>${escapeHtml(message.sender)}</strong> → ${escapeHtml(message.recipient)}
            <span class="muted">${escapeHtml(message.detail || '')}</span>
            <span class="muted"> · term ${message.term} · ${escapeHtml(when)}</span>
          </span>
        </li>`;
      })
      .join('');
  }

  function render(snapshot) {
    const cluster = snapshot.cluster;
    const storage = snapshot.storage || {};

    document.getElementById('m-leader').textContent = cluster.leader_id || 'none';
    document.getElementById('m-leader-meta').textContent =
      `term ${cluster.term} · priority ${cluster.leader_priority}`;
    document.getElementById('m-nodes').textContent = `${cluster.active_nodes}/${cluster.total_nodes}`;
    document.getElementById('m-nodes-meta').textContent = cluster.leader_reachable
      ? 'leader reachable'
      : 'leader not answering';
    document.getElementById('m-availability').textContent = `${cluster.availability_percent}%`;
    document.getElementById('m-storage').textContent = storage.connected ? 'connected' : 'unavailable';
    document.getElementById('m-storage-meta').textContent = storage.bucket || 'not configured';

    document.getElementById('election-badge').textContent = `election: ${cluster.election_state}`;
    document.getElementById('watched-at').textContent = `updated ${new Date().toLocaleTimeString()}`;

    document.getElementById('node-grid').innerHTML = cluster.nodes
      .map((node) => nodeCard(node, cluster.leader_id))
      .join('');

    renderLog(cluster.messages);

    document.getElementById('t-interval').textContent = `${cluster.heartbeat_interval_seconds}s`;
    document.getElementById('t-timeout').textContent = `${cluster.failure_timeout_seconds}s`;
    document.getElementById('t-election').textContent = `${cluster.election_timeout_seconds}s`;
    document.getElementById('t-watchdog').textContent = cluster.watchdog_running ? 'yes' : 'no';
    document.getElementById('t-requests').textContent = cluster.counters.requests_handled;
    document.getElementById('t-uploads').textContent = cluster.counters.uploads_handled;
    document.getElementById('t-uptime').textContent = `${Math.round(cluster.counters.uptime_seconds / 60)}m`;

    paintStatus(
      document.getElementById('system-status'),
      snapshot.status,
      snapshot.status === 'healthy'
        ? 'System healthy'
        : snapshot.status === 'partial'
        ? 'Node unavailable'
        : 'Storage degraded'
    );
  }

  async function refresh() {
    try {
      render(await api.get('/api/monitoring'));
    } catch (error) {
      paintStatus(document.getElementById('system-status'), 'degraded', 'unreachable');
      toast(`Monitoring refresh failed: ${error.message}`, 'bad');
    }
  }

  /* The operator token is kept in sessionStorage only: it is required for the
     administrative actions on this page and must not persist on a shared
     machine after the tab is closed. */
  const TOKEN_KEY = 'cloudarchive.admin_token';

  function operatorToken() {
    const field = document.getElementById('admin-token');
    return (field && field.value.trim()) || sessionStorage.getItem(TOKEN_KEY) || '';
  }

  const tokenField = document.getElementById('admin-token');
  if (tokenField) {
    tokenField.value = sessionStorage.getItem(TOKEN_KEY) || '';
    tokenField.addEventListener('change', () => {
      const value = tokenField.value.trim();
      if (value) sessionStorage.setItem(TOKEN_KEY, value);
      else sessionStorage.removeItem(TOKEN_KEY);
    });
  }

  document.getElementById('btn-election').addEventListener('click', async (event) => {
    const button = event.currentTarget;
    const token = operatorToken();
    if (!token) {
      toast('Enter the operator token first (X-Admin-Token).', 'warn');
      return;
    }
    button.disabled = true;
    button.textContent = 'Running…';
    try {
      const result = await api.adminPost('/api/election/start', token);
      toast(
        result.status === 'completed'
          ? `Election complete: ${result.leader_id} leads term ${result.term}`
          : `Election pending, current term ${result.term}`,
        result.status === 'completed' ? 'ok' : 'warn'
      );
    } catch (error) {
      toast(error.message, 'bad');
    } finally {
      button.disabled = false;
      button.textContent = 'Trigger election';
      refresh();
    }
  });

  poll(refresh, 3000);
})();