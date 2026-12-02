/* Document detail: metadata plus fresh presigned links on demand. */

(() => {
  const docId = window.DOCUMENT_ID;

  function row(label, value, extraClass = '') {
    return `<dt>${escapeHtml(label)}</dt><dd class="${extraClass}">${value}</dd>`;
  }

  function render(document) {
    document.title = `${document.name || document.filename} · CloudArchive`;
    document.getElementById('doc-title').textContent = document.name || document.filename;
    document.getElementById('doc-category').textContent = document.category || 'Other';

    document.getElementById('doc-details').innerHTML = [
      row('File name', `<span class="mono">${escapeHtml(document.filename)}</span>`),
      row('Description', escapeHtml(document.description) || '<span class="muted">No description</span>'),
      row('Category', escapeHtml(document.category || 'Other')),
      row('File type', escapeHtml((document.extension || '').replace('.', '').toUpperCase() || '—')),
      row('Content type', `<span class="mono">${escapeHtml(document.content_type || '—')}</span>`),
      row('Size', formatBytes(document.size_bytes)),
      row('Uploaded', escapeHtml(formatDateTime(document.uploaded_at))),
      row('Uploaded by node', escapeHtml(document.uploaded_by_node || '—')),
      row('ETag', `<span class="mono">${escapeHtml(document.etag || '—')}</span>`),
      row('Storage location', `<span class="mono">${escapeHtml(document.storage_location || '—')}</span>`),
      row('Document ID', `<span class="mono">${escapeHtml(document.id)}</span>`),
    ].join('');

    document.getElementById('storage-bucket').textContent = document.bucket || '—';
    document.getElementById('storage-key').textContent = document.object_key || '—';
    document.getElementById('storage-key').title = document.object_key || '';
    document.getElementById('storage-encryption').textContent = document.encryption || '—';

    const status = document.getElementById('link-status');
    status.textContent = document.url_available
      ? 'A preview link is ready. Links expire after 15 minutes.'
      : 'Metadata loaded, but no link could be generated right now.';
  }

  async function load() {
    try {
      const payload = await api.get(`/api/documents/${encodeURIComponent(docId)}`);
      render(payload.document);
    } catch (error) {
      document.getElementById('doc-title').textContent = 'Document unavailable';
      document.getElementById('doc-details').innerHTML = row(
        'Error',
        `<span class="badge bad">${escapeHtml(error.message)}</span>`
      );
      toast(error.message, 'bad');
    }
  }

  async function openLink(disposition) {
    const status = document.getElementById('link-status');
    status.textContent = 'Requesting a fresh link…';
    try {
      const link = await api.get(
        `/api/documents/${encodeURIComponent(docId)}/link?disposition=${disposition}`
      );
      status.textContent = `Link issued, valid ${Math.round(link.expires_in_seconds / 60)} minutes.`;
      window.open(link.url, '_blank', 'noopener');
    } catch (error) {
      status.textContent = error.message;
      toast(error.message, 'bad');
    }
  }

  document.getElementById('btn-view').addEventListener('click', () => openLink('inline'));
  document.getElementById('btn-download').addEventListener('click', () => openLink('attachment'));
  document.getElementById('btn-refresh').addEventListener('click', load);

  document.getElementById('btn-delete').addEventListener('click', async () => {
    const confirmed = window.confirm(
      'Delete this document? The metadata record and the stored S3 object will both be removed.'
    );
    if (!confirmed) return;
    try {
      const result = await api.del(`/api/documents/${encodeURIComponent(docId)}`);
      toast(result.message || 'Document deleted', 'ok');
      window.setTimeout(() => {
        window.location.href = '/documents';
      }, 700);
    } catch (error) {
      toast(error.message, 'bad');
    }
  });

  load();
})();