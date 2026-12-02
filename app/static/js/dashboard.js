/* Dashboard: real metrics, upload flow and cluster summary.
 *
 * One request per refresh (/api/monitoring) keeps every number on the page
 * consistent with every other number: they are read from the same instant.
 */

(() => {
  const fileInput = document.getElementById('file-input');
  const dropzone = document.getElementById('dropzone');
  const filePill = document.getElementById('file-pill');
  const fileName = document.getElementById('file-name');
  const fileSize = document.getElementById('file-size');
  const progress = document.getElementById('upload-progress');
  const progressBar = progress ? progress.querySelector('span') : null;
  const uploadButton = document.getElementById('upload-button');
  const uploadReset = document.getElementById('upload-reset');
  const uploadHint = document.getElementById('upload-hint');
  const form = document.getElementById('upload-form');

  let selectedFile = null;

  /* ---------- upload ---------- */

  function pickFile(file) {
    if (!file) return;
    selectedFile = file;
    fileName.textContent = file.name;
    fileSize.textContent = formatBytes(file.size);
    filePill.hidden = false;
    uploadReset.hidden = false;
    uploadHint.textContent = 'File selected. Add a name and category, then upload.';
    progress.hidden = true;
    progress.className = 'progress';
    if (progressBar) progressBar.style.width = '0';
  }

  function clearFile() {
    selectedFile = null;
    fileInput.value = '';
    filePill.hidden = true;
    uploadReset.hidden = true;
    progress.hidden = true;
    progress.className = 'progress';
    uploadHint.textContent = 'Files are validated, then stored in Amazon S3.';
  }

  dropzone.addEventListener('click', () => fileInput.click());
  dropzone.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      fileInput.click();
    }
  });

  fileInput.addEventListener('change', () => pickFile(fileInput.files[0]));

  ['dragenter', 'dragover'].forEach((name) =>
    dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dropzone.classList.add('is-over');
    })
  );

  ['dragleave', 'drop'].forEach((name) =>
    dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dropzone.classList.remove('is-over');
    })
  );

  dropzone.addEventListener('drop', (event) => {
    const files = event.dataTransfer && event.dataTransfer.files;
    if (files && files.length) pickFile(files[0]);
  });

  uploadReset.addEventListener('click', clearFile);

  form.addEventListener('submit', async (event) => {
    event.preventDefault();

    if (!selectedFile) {
      toast('Choose a document first.', 'warn');
      return;
    }

    const body = new FormData();
    body.append('file', selectedFile);
    body.append('name', document.getElementById('doc-name').value);
    body.append('description', document.getElementById('doc-description').value);
    body.append('category', document.getElementById('doc-category').value);

    uploadButton.disabled = true;
    uploadButton.textContent = 'Uploading…';
    progress.hidden = false;
    progress.className = 'progress';

    try {
      const result = await api.upload('/api/upload', body, (percent) => {
        if (progressBar) progressBar.style.width = `${percent}%`;
      });

      progress.className = 'progress is-done';
      if (progressBar) progressBar.style.width = '100%';

      const doc = result.document || {};
      toast(result.message || 'Document uploaded successfully', 'ok');
      uploadHint.textContent = result.warning || `Stored in ${doc.bucket || 'S3'} as ${doc.object_key || doc.id}`;

      document.getElementById('doc-name').value = '';
      document.getElementById('doc-description').value = '';
      setTimeout(clearFile, 1200);
      refresh();
    } catch (error) {
      progress.className = 'progress is-failed';
      toast(error.message || 'Upload failed', 'bad');
      uploadHint.textContent = error.message || 'Upload failed.';
    } finally {
      uploadButton.disabled = false;
      uploadButton.textContent = 'Upload document';
    }
  });

  /* ---------- render ---------- */

  function renderMetrics(summary) {
    const total = summary.total_documents || 0;
    document.getElementById('metric-total').textContent = total;
    document.getElementById('metric-total-meta').textContent =
      total === 1 ? '1 archived document' : `${total} archived documents`;
    document.getElementById('metric-today').textContent = summary.uploaded_today || 0;
    document.getElementById('metric-storage').textContent = formatBytes(summary.total_bytes);
  }

  function renderCluster(cluster) {
    document.getElementById('cluster-leader').textContent = cluster.leader_id || 'none';
    document.getElementById('cluster-term').textContent = cluster.term;
    document.getElementById('cluster-election').textContent = cluster.election_state;
    document.getElementById('cluster-interval').textContent = `${cluster.heartbeat_interval_seconds}s`;
    document.getElementById('cluster-availability').textContent =
      `${cluster.active_nodes}/${cluster.total_nodes} (${cluster.availability_percent}%)`;

    document.getElementById('metric-nodes').textContent = `${cluster.active_nodes}/${cluster.total_nodes}`;
    document.getElementById('metric-nodes-meta').textContent = cluster.leader_id
      ? `leader: ${cluster.leader_id}`
      : 'no leader elected';

    const container = document.getElementById('cluster-nodes');
    container.innerHTML = cluster.nodes
      .map((node) => {
        const kind = !node.reachable ? 'bad' : node.node_id === cluster.leader_id ? 'ok' : '';
        const label = !node.reachable ? 'unreachable' : node.role;
        return `<div style="display:flex; justify-content:space-between; gap:10px; padding:4px 0">
          <span>${escapeHtml(node.node_id)}${node.is_local ? ' <span class="muted">(this node)</span>' : ''}</span>
          <span class="badge ${kind}">${escapeHtml(label || '—')}</span>
        </div>`;
      })
      .join('');

    paintStatus(
      document.getElementById('system-status'),
      cluster.active_nodes === cluster.total_nodes ? 'healthy' : 'partial',
      cluster.active_nodes === cluster.total_nodes
        ? 'All nodes online'
        : `${cluster.total_nodes - cluster.active_nodes} node down`
    );
  }

  function renderStorage(storage) {
    const badge = document.getElementById('storage-badge');
    if (storage.connected) {
      badge.className = 'badge ok';
      badge.textContent = 'connected';
    } else {
      badge.className = 'badge bad';
      badge.textContent = storage.reason || 'unavailable';
    }
    document.getElementById('storage-bucket').textContent = storage.bucket || 'not configured';
    document.getElementById('storage-credential').textContent = storage.credential_source || 'unknown';
  }

  function renderCategoryBars(categories, total) {
    const container = document.getElementById('category-bars');
    const entries = Object.entries(categories || {});
    if (!entries.length) {
      container.innerHTML = '<div class="muted small">No documents yet.</div>';
      return;
    }
    const max = Math.max(...entries.map(([, count]) => count), 1);
    container.innerHTML = entries
      .sort((a, b) => b[1] - a[1])
      .map(([label, count]) => {
        const width = Math.round((count / max) * 100);
        return `<div class="bar-row">
          <span title="${escapeHtml(label)}">${escapeHtml(label)}</span>
          <span class="bar-track"><span class="bar-fill" style="width:${width}%"></span></span>
          <span class="bar-count">${count}</span>
        </div>`;
      })
      .join('');
    if (!total) container.innerHTML = '<div class="muted small">No documents yet.</div>';
  }

  function renderActivity(items) {
    const list = document.getElementById('activity-list');
    if (!items || !items.length) {
      list.innerHTML = '<li><div class="body"><div class="muted small">No activity yet on this node.</div></div></li>';
      return;
    }
    list.innerHTML = items
      .map((item) => {
        const isDelete = item.kind === 'delete';
        return `<li>
          <span class="icon ${isDelete ? 'del' : ''}">${isDelete ? '−' : '+'}</span>
          <span class="body">
            <span class="title">${escapeHtml(item.label)}</span>
            <span class="time">${isDelete ? 'deleted' : 'uploaded'} on node ${escapeHtml(item.node)} · ${escapeHtml(formatDateTime(item.at))}</span>
          </span>
        </li>`;
      })
      .join('');
  }

  async function loadRecent() {
    const body = document.getElementById('recent-body');
    try {
      const payload = await api.get('/api/documents');
      const documents = payload.documents || [];
      if (!documents.length) {
        body.innerHTML = '<tr><td colspan="4" class="muted">No documents yet. Upload one above or seed the archive.</td></tr>';
        return;
      }
      body.innerHTML = documents
        .slice(0, 6)
        .map(
          (doc) => `<tr>
            <td><a href="/documents/${encodeURIComponent(doc.id)}">${escapeHtml(doc.name || doc.filename)}</a>
              <div class="muted small mono">${escapeHtml(doc.filename)}</div></td>
            <td><span class="badge">${escapeHtml(doc.category || 'Other')}</span></td>
            <td class="nowrap">${formatBytes(doc.size_bytes)}</td>
            <td class="nowrap muted small">${escapeHtml(formatDateTime(doc.uploaded_at))}</td>
          </tr>`
        )
        .join('');
    } catch (error) {
      body.innerHTML = `<tr><td colspan="4" class="muted">Could not load documents: ${escapeHtml(error.message)}</td></tr>`;
    }
  }

  async function refresh() {
    try {
      const snapshot = await api.get('/api/monitoring');
      renderMetrics(snapshot.summary || {});
      renderCluster(snapshot.cluster);
      renderStorage(snapshot.storage || {});
      renderCategoryBars((snapshot.summary || {}).categories, (snapshot.summary || {}).total_documents);
      renderActivity(snapshot.activity);
    } catch (error) {
      paintStatus(document.getElementById('system-status'), 'degraded', 'unreachable');
      document.getElementById('metric-total-meta').textContent = 'backend unreachable';
      toast(`Status refresh failed: ${error.message}`, 'bad');
    }
    await loadRecent();
  }

  poll(refresh, 5000);
})();