// Same-origin API client. The session token is readable only from this origin (no CORS) and is sent on every
// state-changing request; the server also checks Origin, Host and Content-Type.
let token = null;

async function session() {
  if (!token) {
    const r = await fetch('/api/session', { credentials: 'same-origin' });
    if (!r.ok) throw new Error('Cannot open a dashboard session (' + r.status + ')');
    token = (await r.json()).token;
  }
  return token;
}

async function parse(r) {
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || 'Request failed: ' + r.status);
  return data;
}

export const get = (path) => fetch('/api' + path, { credentials: 'same-origin' }).then(parse);

export async function post(path, body = {}) {
  const t = await session();
  const r = await fetch('/api' + path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Factory-Token': t },
    body: JSON.stringify(body),
  });
  if (r.status === 403) token = null; // a restarted server issues a new token
  return parse(r);
}

export const qs = (o) => {
  const p = Object.entries(o).filter(([, v]) => v);
  return p.length ? '?' + new URLSearchParams(p).toString() : '';
};
