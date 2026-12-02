/* Documents: search, filtering and deletion against the real archive. */

(() => {
  const form = document.getElementById('filter-form');
  const body = document.getElementById('documents-body');
  const countBadge = document.getElementById('result-count');
  const dialog = document.getElementById('confirm-dialog');
  const confirmText = document.getElementById('confirm-text');
  const confirmCancel = document.getElementById('confirm-cancel');
  const confirmOk = document.getElementById('confirm-ok');

  let pendingDelete = null;

  function currentQuery() {
    const params = new URLSearchParams();
    const q = document.getElementById('filter-q').value.trim();
    const category = document.getElementById('filter-category').value;
    const from = document.getElementById('filter-from').value;
    const to = document.getElementById('filter-to').value;
    if (q) params.set('q', q);
    if (category) params.set('category', category);
    if (from) params.set('from', from);
    if (to) params.set('to', to);
    return params.toString();
  }

  function row(doc) {
    return `<tr>
      <td>
        <a href="/documents/${encodeURIComponent(doc.id)}"><strong>${escapeHtml(doc.name || doc.filename)}</strong></a>
        <div class="muted small mono">${escapeHtml(doc.filename)}</div>
      </td>
      <td><span class="badge">${escapeHtml(doc.category || 'Other')}</span></td>
      <td class="mono">${escapeHtml((doc.extension || '').replace('.', '').toUpperCase() || '—')}</td>
      <td class="nowrap">${formatBytes(doc.size_bytes)}</td>
      <td class="nowrap muted small">${escapeHtml(formatDateTime(doc.uploaded_at))}</td>
      <td style="text-align:right; white-space:nowrap">
        <a class="btn btn-sm" href="/documents/${encodeURIComponent(doc.id)}">View</a>
        <button class="btn btn-sm" data-download="${escapeHtml(doc.id)}">Download</button>
        <button class="btn btn-sm btn-danger" data-delete="${escapeHtml(doc.id)}" data-name="${escapeHtml(doc.name || doc.filename)}">Delete</button>
      </td>
    </tr>`;
  }

  async function load() {
    body.innerHTML = '<tr><td colspan="6" class="muted">Loading documents…</td></tr>';
    try {
      const query = currentQuery();
      const payload = await api.get(`/api/documents${query ? `?${query}` : ''}`);
      const documents = payload.documents || [];

      countBadge.textContent = `${payload.count} ${payload.count === 1 ? 'document' : 'documents'}`;

      if (!documents.length) {
        body.innerHTML =
          '<tr><td colspan="6"><div class="empty"><h3>No matching documents</h3>' +
          '<p class="muted">Adjust the filters or upload a new document.</p></div></td></tr>';
        return;
      }
      body.innerHTML = documents.map(row).join('');
    } catch (error) {
      body.innerHTML = `<tr><td colspan="6" class="muted">Could not load documents: ${escapeHtml(error.message)}</td></tr>`;
      countBadge.textContent = 'error';
    }
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    load();
  });

  document.getElementById('filter-reset').addEventListener('click', () => {
    form.reset();
    load();
  });

  // Debounced search: typing filters without hammering the API.
  let timer = null;
  document.getElementById('filter-q').addEventListener('input', () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(load, 320);
  });

  document.getElementById('filter-category').addEventListener('change', load);

  body.addEventListener('click', async (event) => {
    const downloadId = event.target.getAttribute('data-download');
    if (downloadId) {
      try {
        const link = await api.get(
          `/api/documents/${encodeURIComponent(downloadId)}/link?disposition=attachment`
        );
        window.location.href = link.url;
      } catch (error) {
        toast(error.message, 'bad');
      }
      return;
    }

    const deleteId = event.target.getAttribute('data-delete');
    if (deleteId) {
      pendingDelete = deleteId;
      confirmText.textContent = `“${event.target.getAttribute('data-name')}” will be removed from the archive and from S3.`;
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else if (window.confirm(confirmText.textContent)) doDelete();
    }
  });

  confirmCancel.addEventListener('click', () => {
    pendingDelete = null;
    dialog.close();
  });

  confirmOk.addEventListener('click', () => {
    dialog.close();
    doDelete();
  });

  async function doDelete() {
    if (!pendingDelete) return;
    const id = pendingDelete;
    pendingDelete = null;
    try {
      const result = await api.del(`/api/documents/${encodeURIComponent(id)}`);
      toast(result.message || 'Document deleted', 'ok');
      if (result.warning) toast(result.warning, 'warn');
      load();
    } catch (error) {
      toast(error.message, 'bad');
    }
  }

  load();
})();