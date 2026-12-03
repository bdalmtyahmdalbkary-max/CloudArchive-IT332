/* Shared helpers: fetch wrappers, formatting, toasts.
 *
 * Every page talks to the real API through this module. There is no mock data
 * path anywhere in the frontend, so what the interface shows is what the backend
 * returned.
 */

const api = (() => {
  async function request(path, options = {}) {
    const response = await fetch(path, {
      headers: { Accept: 'application/json', ...(options.headers || {}) },
      ...options,
    });

    let payload = null;
    try {
      payload = await response.json();
    } catch (err) {
      payload = null;
    }

    if (!response.ok) {
      const message =
        (payload && (payload.message || payload.error)) || `Request failed (${response.status})`;
      const error = new Error(message);
      error.status = response.status;
      error.payload = payload;
      throw error;
    }
    return payload;
  }

  return {
    get: (path) => request(path),
    post: (path, body) =>
      request(path, {
        method: 'POST',
        headers: body ? { 'Content-Type': 'application/json' } : {},
        body: body ? JSON.stringify(body) : undefined,
      }),
    del: (path) => request(path, { method: 'DELETE' }),

    /** Admin calls carry the operator token the user typed on the page. */
    adminPost: (path, token, body) =>
      request(path, {
        method: 'POST',
        headers: token ? { 'X-Admin-Token': token } : {},
        body: body ? JSON.stringify(body) : undefined,
      }),

    adminGet: (path, token) =>
      request(path, { headers: token ? { 'X-Admin-Token': token } : {} }),

    /** Multipart upload with progress; XHR because fetch has no upload progress. */
    upload(path, formData, onProgress) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', path);
        xhr.setRequestHeader('Accept', 'application/json');

        xhr.upload.addEventListener('progress', (event) => {
          if (event.lengthComputable && onProgress) {
            onProgress(Math.round((event.loaded / event.total) * 100));
          }
        });

        xhr.addEventListener('load', () => {
          let payload = null;
          try {
            payload = JSON.parse(xhr.responseText);
          } catch (err) {
            payload = null;
          }
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve(payload);
          } else {
            const error = new Error(
              (payload && (payload.message || payload.error)) || `Upload failed (${xhr.status})`
            );
            error.status = xhr.status;
            error.payload = payload;
            reject(error);
          }
        });

        xhr.addEventListener('error', () => reject(new Error('Network error during upload')));
        xhr.addEventListener('abort', () => reject(new Error('Upload cancelled')));
        xhr.send(formData);
      });
    },
  };
})();

/* ---------- formatting ---------- */

function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let size = value / 1024;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(size >= 10 ? 0 : 1)} ${units[unit]}`;
}

function formatDateTime(iso) {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  return date.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function formatRelative(seconds) {
  if (seconds === null || seconds === undefined) return '—';
  const value = Number(seconds);
  if (Number.isNaN(value)) return '—';
  if (value < 1) return 'just now';
  if (value < 60) return `${value.toFixed(1)}s ago`;
  if (value < 3600) return `${Math.round(value / 60)}m ago`;
  return `${Math.round(value / 3600)}h ago`;
}

function escapeHtml(value) {
  return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, (char) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  })[char]);
}

/* ---------- toasts ---------- */

function toast(message, kind = 'info', timeout = 4200) {
  const stack = document.getElementById('toast-stack');
  if (!stack) return;
  const element = document.createElement('div');
  element.className = `toast ${kind}`;
  element.textContent = message;
  stack.appendChild(element);
  window.setTimeout(() => {
    element.style.opacity = '0';
    element.style.transition = 'opacity .2s';
    window.setTimeout(() => element.remove(), 220);
  }, timeout);
}

/* ---------- status pill ---------- */

function paintStatus(element, state, label) {
  if (!element) return;
  element.dataset.state = state;
  const text = element.querySelector('.label');
  if (text) text.textContent = label;
}

/** Poll a callback on an interval, pausing while the tab is hidden. */
function poll(callback, intervalMs) {
  let timer = null;

  const tick = async () => {
    if (document.hidden) return;
    try {
      await callback();
    } catch (err) {
      /* callers surface their own errors */
    }
  };

  tick();
  timer = window.setInterval(tick, intervalMs);

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) tick();
  });

  return () => window.clearInterval(timer);
}