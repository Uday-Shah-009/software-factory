import { useEffect, useState } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

export const when = (at) => (at ? new Date(at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '—');
export const ago = (at) => {
  if (!at) return '—';
  const s = (Date.now() - new Date(at).getTime()) / 1000;
  if (s < 60) return 'just now';
  if (s < 3600) return Math.round(s / 60) + ' min ago';
  if (s < 86400) return Math.round(s / 3600) + ' h ago';
  return Math.round(s / 86400) + ' d ago';
};
export const dur = (sec) => (sec == null ? '—' : sec < 90 ? sec.toFixed(1) + ' s' : (sec / 60).toFixed(1) + ' min');
export const num = (n) => (n == null ? '—' : Number(n).toLocaleString());
export const pct = (r) => (r == null ? '—' : (r * 100).toFixed(1) + '%');
export const words = (s) => (s || '').replaceAll('-', ' ');

// Status → visual tone. The label is always the engine's own word.
const TONE = {
  completed: 'ok', passed: 'ok', approved: 'ok', done: 'ok', 'spec-saved': 'ok', started: 'ok',
  running: 'run', active: 'run', 'in-intake': 'run', executing: 'run',
  failed: 'bad', blocked: 'bad', declined: 'bad', rejected: 'bad',
  ready: 'warn', paused: 'warn', queued: 'warn', proposed: 'warn', pending: 'idle',
  cancelled: 'idle', 'not executed': 'idle', 'not configured': 'idle', superseded: 'idle', invalidated: 'warn',
};
export function Badge({ s, children }) {
  return <span className={'badge ' + (TONE[s] || 'idle')}>{children || words(s)}</span>;
}

export function Card({ title, actions, children, className = '' }) {
  return (
    <section className={'card ' + className}>
      {(title || actions) && (
        <header>
          {title && <h3>{title}</h3>}
          {actions && <div className="actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function Stat({ label, value, hint, tone }) {
  return (
    <div className={'stat ' + (tone || '')}>
      <small>{label}</small>
      <strong>{value}</strong>
      {hint && <span>{hint}</span>}
    </div>
  );
}

export const Empty = ({ children }) => <p className="empty">{children}</p>;
export const Md = ({ children }) => (
  <div className="md">
    <Markdown remarkPlugins={[remarkGfm]}>{children || ''}</Markdown>
  </div>
);
export const Pre = ({ children }) => <pre className="pre">{children}</pre>;

export function Loading({ q, children }) {
  if (q.isLoading) return <p className="muted">Loading…</p>;
  if (q.isError) return <p className="error">Cannot load: {q.error.message}</p>;
  return children(q.data);
}

export function Drawer({ open, onClose, title, children }) {
  useEffect(() => {
    if (!open) return;
    const k = (e) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', k);
    return () => window.removeEventListener('keydown', k);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="scrim" onClick={onClose}>
      <aside className="drawer" role="dialog" aria-label={title} onClick={(e) => e.stopPropagation()}>
        <header>
          <h3>{title}</h3>
          <button className="ghost" onClick={onClose} aria-label="Close">✕</button>
        </header>
        <div className="drawerBody">{children}</div>
      </aside>
    </div>
  );
}

// An action button that runs a mutation and shows the engine's answer (success or refusal) inline.
export function Action({ run, children, className = '', disabled, title, confirm }) {
  const [state, setState] = useState({ busy: false, error: null });
  const go = async () => {
    if (confirm && !window.confirm(confirm)) return;
    setState({ busy: true, error: null });
    try {
      await run();
      setState({ busy: false, error: null });
    } catch (e) {
      setState({ busy: false, error: e.message });
    }
  };
  return (
    <span className="actionWrap">
      <button className={className} disabled={disabled || state.busy} title={title} onClick={go}>
        {state.busy ? 'Working…' : children}
      </button>
      {state.error && <span className="error small" role="alert">{state.error}</span>}
    </span>
  );
}

// Measured value or an explicit "not available" with the reason; never a placeholder number.
export function Metric({ label, m, format = (x) => x, field = 'value' }) {
  if (!m || !m.available)
    return <Stat label={label} value={<span className="na">not available</span>} hint={m?.note || 'no data'} />;
  const v = m[field] ?? m.mean;
  return <Stat label={label} value={format(v)} hint={(m.n != null ? 'n=' + m.n + ' · ' : '') + (m.note || '')} />;
}

export function Bars({ rows, format = (x) => x }) {
  const max = Math.max(...rows.map((r) => r.value), 0) || 1;
  return (
    <div className="bars">
      {rows.map((r) => (
        <div className="bar" key={r.label}>
          <span className="barLabel" title={r.label}>{r.label}</span>
          <span className="barTrack"><span style={{ width: (100 * r.value) / max + '%' }} /></span>
          <span className="barValue">{format(r.value)}</span>
        </div>
      ))}
    </div>
  );
}
