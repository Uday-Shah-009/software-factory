import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { get } from './api.js';
import { Badge, Drawer, Loading, Md, Pre, dur, num, when, words } from './ui.jsx';

const W = 190, H = 70, GX = 70, GY = 22, PAD = 16;

// Layout comes from the engine's layers (dependency depth); the dashboard only draws it.
function layout(nodes) {
  const cols = {};
  nodes.forEach((n) => (cols[n.layer] ||= []).push(n));
  const pos = {};
  Object.entries(cols).forEach(([layer, list]) =>
    list.forEach((n, i) => (pos[n.id] = { x: PAD + layer * (W + GX), y: PAD + i * (H + GY) })),
  );
  const width = PAD * 2 + (Math.max(...nodes.map((n) => n.layer)) + 1) * (W + GX) - GX;
  const height = PAD * 2 + Math.max(...Object.values(cols).map((c) => c.length)) * (H + GY) - GY;
  return { pos, width, height };
}

const flagText = (n) =>
  [n.parallel_with?.length && 'parallel', n.repaired && 'auto-repaired', n.invalidated && 'invalidated', n.superseded && 'superseded', n.violations && 'violation']
    .filter(Boolean);

export function WorkflowGraph({ taskRef }) {
  const q = useQuery({ queryKey: ['graph', taskRef], queryFn: () => get(`/tasks/${taskRef}/graph`), refetchInterval: 4000 });
  const [pick, setPick] = useState(null);
  return (
    <Loading q={q}>
      {(g) => {
        if (!g.nodes.length) return <p className="muted">This task has no stages.</p>;
        const { pos, width, height } = layout(g.nodes);
        return (
          <>
            <div className="legend">
              {['completed', 'running', 'ready', 'pending', 'failed', 'blocked'].map((s) => <Badge key={s} s={s} />)}
              <span className="legendNote">◆ approval · ⇉ parallel · ↻ auto-repaired · ⚠ invalidated or violation</span>
            </div>
            <div className="graphWrap">
              <svg viewBox={`0 0 ${width} ${height}`} width={width} height={height} role="img" aria-label={'Workflow of ' + g.title}>
                {g.nodes.flatMap((n) =>
                  n.depends_on.filter((d) => pos[d]).map((d) => {
                    const a = pos[d], b = pos[n.id];
                    const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2, mx = (x1 + x2) / 2;
                    return <path key={d + n.id} className={'edge ' + n.status} d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`} />;
                  }),
                )}
                {g.nodes.map((n) => {
                  const p = pos[n.id];
                  const flags = flagText(n);
                  return (
                    <g key={n.id} className={'gnode ' + n.status + (n.type === 'approval' ? ' approval' : '')} transform={`translate(${p.x},${p.y})`}
                      tabIndex={0} role="button" aria-label={`${words(n.id)}: ${n.status}${flags.length ? ', ' + flags.join(', ') : ''}`}
                      onClick={() => setPick(n.id)} onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && setPick(n.id)}>
                      <rect width={W} height={H} rx="10" />
                      <rect className="stripe" width="5" height={H} rx="2" />
                      <text x="16" y="24" className="gtitle">{(n.type === 'approval' ? '◆ ' : '') + words(n.id).slice(0, 22)}</text>
                      <text x="16" y="43" className="gsub">{(n.agent || n.type) + (n.repo ? ' · ' + n.repo : '')}</text>
                      <text x="16" y="60" className="gsub">
                        {n.status}{n.attempt > 1 ? ' · try ' + n.attempt : ''}{n.duration != null ? ' · ' + dur(n.duration) : ''}
                      </text>
                      <text x={W - 10} y="22" textAnchor="end" className="gflags">
                        {(n.parallel_with?.length ? '⇉' : '') + (n.repaired ? '↻' : '') + (n.invalidated || n.violations ? '⚠' : '')}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>
            <StageDrawer taskRef={taskRef} stage={pick} onClose={() => setPick(null)} />
          </>
        );
      }}
    </Loading>
  );
}

export function StageDrawer({ taskRef, stage, onClose }) {
  const q = useQuery({ queryKey: ['stage', taskRef, stage], queryFn: () => get(`/tasks/${taskRef}/stages/${stage}`), enabled: !!stage });
  return (
    <Drawer open={!!stage} onClose={onClose} title={words(stage)}>
      <Loading q={q}>
        {(s) => (
          <>
            <dl className="kv">
              <dt>Status</dt><dd><Badge s={s.status} /></dd>
              <dt>Type</dt><dd>{s.type}</dd>
              <dt>Agent</dt><dd>{s.agent || '—'}</dd>
              <dt>Repository</dt><dd>{s.repo || '—'}</dd>
              <dt>Depends on</dt><dd>{s.depends_on?.map(words).join(', ') || 'nothing'}</dd>
              <dt>Attempt</dt><dd>{s.attempt} of {s.policy?.attempt_limit ?? '—'}</dd>
            </dl>
            <h4>Attempts</h4>
            {s.attempts?.length ? (
              <table className="tbl">
                <thead><tr><th>#</th><th>Started</th><th>Outcome</th><th>Duration</th></tr></thead>
                <tbody>
                  {s.attempts.map((a, i) => (
                    <tr key={i}><td>{a.attempt}</td><td>{when(a.started)}</td><td><Badge s={a.outcome} /></td><td>{dur(a.duration)}</td></tr>
                  ))}
                </tbody>
              </table>
            ) : <p className="muted">Not started.</p>}
            <h4>Runtime invocations</h4>
            {s.invocations?.length ? s.invocations.map((v, i) => (
              <p key={i} className="small">
                Attempt {v.attempt}: {v.runtime} · model <b>{v.model}</b> ({v.tier}){v.fallback ? ' · fallback' : ''} — {v.reasons?.join('; ')}
              </p>
            )) : <p className="muted">None recorded.</p>}
            <h4>Reported usage</h4>
            {s.usage?.length ? (
              <ul className="plain small">{s.usage.map((u, i) => <li key={i}>{u.metric}: {num(u.amount)} <span className="muted">({u.source})</span></li>)}</ul>
            ) : <p className="muted">No usage reported by the runtime.</p>}
            <h4>Policy</h4>
            <Pre>{JSON.stringify(s.policy, null, 2)}</Pre>
            <h4>Evidence</h4>
            {!s.output ? <p className="muted">No evidence recorded.</p> : s.type === 'command' ? <Pre>{s.output}</Pre> : <Md>{s.output}</Md>}
          </>
        )}
      </Loading>
    </Drawer>
  );
}
