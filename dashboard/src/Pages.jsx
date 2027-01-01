import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { get, post, qs } from './api.js';
import { WorkflowGraph } from './Graph.jsx';
import { TaskRow } from './Tasks.jsx';
import { Action, Badge, Bars, Card, Empty, Loading, Md, Metric, Pre, Stat, ago, dur, num, pct, when, words } from './ui.jsx';

// ---------------- Overview ----------------
export function Overview() {
  const q = useQuery({ queryKey: ['overview'], queryFn: () => get('/overview'), refetchInterval: 5000 });
  return (
    <div className="page">
      <Loading q={q}>
        {(o) => {
          const active = o.tasks.filter((t) => t.status === 'active' || t.status === 'paused');
          const queued = o.requests.filter((r) => r.status === 'queued').length;
          return (
            <>
              <div className="stats">
                <Stat label="Active tasks" value={o.counts.active} hint={o.counts.paused ? o.counts.paused + ' paused' : 'none paused'} tone="run" />
                <Stat label="Pending approvals" value={o.approvals.length} hint={o.approvals.length ? 'waiting for you' : 'nothing waiting'} tone={o.approvals.length ? 'warn' : ''} />
                <Stat label="Running agents" value={o.running_agents.length} hint="claimed stages, as recorded by the engine" />
                <Stat label="Completed" value={o.counts.completed} hint={o.counts.cancelled ? o.counts.cancelled + ' cancelled' : ''} tone="ok" />
                <Stat label="Failed or blocked" value={o.counts.blocked} tone={o.counts.blocked ? 'bad' : ''} />
                <Stat label="Repositories" value={o.repositories.length} hint={o.repositories.join(', ') || 'none registered'} />
              </div>
              <div className="grid2">
                <Card title="Needs your attention">
                  {!o.approvals.length && !queued && !o.counts.blocked ? <Empty>Nothing needs a decision right now.</Empty> : (
                    <ul className="plain">
                      {o.approvals.map((a) => <li key={a.task_ref + a.stage}><a href={'#/tasks/' + a.task_ref}>{a.task}</a>: checkpoint <b>{words(a.stage)}</b> is waiting for approval</li>)}
                      {o.tasks.filter((t) => t.status === 'blocked').map((t) => <li key={t.id}><a href={'#/tasks/' + t.id}>{t.title}</a>: {t.pending_action}</li>)}
                      {queued > 0 && <li><a href="#/tasks">{queued} request(s)</a> queued for a runtime session (<code>/factory inbox</code>)</li>}
                    </ul>
                  )}
                </Card>
                <Card title="Factory health" actions={<Badge s={o.health.ok ? 'completed' : 'failed'}>{o.health.ok ? 'healthy' : 'issues'}</Badge>}>
                  <p className="small muted">Doctor: {o.health.counts.ok} ok · {o.health.counts.warn} warnings · {o.health.counts.fail} failures</p>
                  {o.health.issues.length ? (
                    <ul className="plain small">{o.health.issues.map((i, k) => <li key={k}><Badge s={i.status === 'fail' ? 'failed' : 'ready'}>{i.status}</Badge> {i.area} · {i.name}: {i.detail} <span className="muted">— {i.fix}</span></li>)}</ul>
                  ) : <Empty>All doctor checks pass.</Empty>}
                </Card>
              </div>
              <Card title="Active tasks">
                {active.length ? <div className="list">{active.map((t) => <TaskRow key={t.id} t={t} />)}</div> : <Empty>No active task. Queue a request in Tasks.</Empty>}
              </Card>
              <div className="grid2">
                <Card title="Budget consumption">
                  {!o.budgets.length ? <Empty>No active governed task.</Empty> : o.budgets.map((b) => (
                    <div key={b.task_ref} className="budgetMini">
                      <b>{b.task}</b>
                      {!b.governed ? <p className="muted small">Ungoverned run: nothing metered.</p> : b.budgets.filter((x) => x.metered !== false && x.limit).map((x) => (
                        <div key={x.budget} className="bar">
                          <span className="barLabel">{words(x.budget)}</span>
                          <span className="barTrack"><span className={x.exhausted ? 'bad' : ''} style={{ width: Math.min(100, (100 * (x.used || 0)) / x.limit) + '%' }} /></span>
                          <span className="barValue">{num(x.used)} / {num(x.limit)}</span>
                          {x.overshoot && <span className="warn small block">{x.in_flight.length} agent(s) in flight: may overshoot{x.overshoot.estimate != null ? ` by ~${num(x.overshoot.estimate)} tokens (estimate)` : ''}</span>}
                        </div>
                      ))}
                    </div>
                  ))}
                </Card>
                <Card title="Recent activity">
                  <ol className="timeline compact">
                    {o.recent.slice(0, 12).map((e) => (
                      <li key={e.task_ref + e.seq}><time>{ago(e.at)}</time><span><b>{words(e.event)}</b> <span className="muted">· {e.stage ? words(e.stage) + ' · ' : ''}<a href={'#/tasks/' + e.task_ref}>{e.task}</a></span></span></li>
                    ))}
                  </ol>
                </Card>
              </div>
            </>
          );
        }}
      </Loading>
    </div>
  );
}

// ---------------- Workflows ----------------
export function Workflows({ route, tasks }) {
  const settings = useQuery({ queryKey: ['settings'], queryFn: () => get('/settings') });
  const list = tasks || [];
  const ref = route[1] || (list.find((t) => t.status === 'active') || list[0])?.id;
  return (
    <div className="page">
      <Card title="Workflow explorer" actions={list.length > 0 && (
        <select aria-label="Task" value={ref} onChange={(e) => (location.hash = '#/workflows/' + e.target.value)}>
          {list.map((t) => <option key={t.id} value={t.id}>{t.title} ({t.status})</option>)}
        </select>
      )}>
        {ref ? <WorkflowGraph taskRef={ref} /> : <Empty>No task yet.</Empty>}
        <p className="note">Columns are dependency depth as the engine computes it. Click a stage for its agent, timings, attempts, evidence, test results and policy.</p>
      </Card>
      <Card title="Configured workflows">
        <Loading q={settings}>
          {(s) => (
            <table className="tbl">
              <thead><tr><th>Workflow</th><th>Repositories it covers</th></tr></thead>
              <tbody>{Object.entries(s.workflows).map(([w, r]) => <tr key={w}><td><code>{w}</code></td><td>{r.join(', ') || '—'}</td></tr>)}</tbody>
            </table>
          )}
        </Loading>
      </Card>
    </div>
  );
}

// ---------------- Agents ----------------
export function Runtimes() {
  const q = useQuery({ queryKey: ['runtimes'], queryFn: () => get('/runtimes'), refetchInterval: 10000 });
  return (
    <Loading q={q}>
      {(d) => (
        <>
          {d.runtimes.map((r) => (
            <Card key={r.name} title={'Runtime · ' + r.name} actions={<Badge s={r.connection === 'executing' ? 'running' : 'idle'}>{r.connection}</Badge>}>
              <p className="small">{r.connection_detail}</p>
              <dl className="kv">
                <dt>Capabilities</dt><dd>{r.capabilities.join(', ')}</dd>
                <dt>Model mapping</dt><dd>{Object.entries(r.models || {}).map(([k, v]) => `${k} → ${v}`).join(' · ') || '—'}</dd>
                <dt>Last invocation</dt><dd>{when(r.last_invocation)}</dd>
                <dt>Adapter checks</dt>
                <dd>{r.checks.map((c) => <div key={c.name} className="small"><Badge s={c.ok ? 'completed' : 'failed'}>{c.ok ? 'ok' : 'missing'}</Badge> {c.name}: {c.detail}</div>)}</dd>
              </dl>
            </Card>
          ))}
          <p className="note">{d.note}</p>
        </>
      )}
    </Loading>
  );
}

export function Agents() {
  const q = useQuery({ queryKey: ['agents'], queryFn: () => get('/agents'), refetchInterval: 5000 });
  return (
    <div className="page">
      <Runtimes />
      <Card title="Agent invocations">
        <Loading q={q}>
          {(d) => !d.agents.length ? <Empty>No agent has run yet.</Empty> : (
            <div className="scrollX">
              <table className="tbl">
                <thead><tr><th>Role</th><th>Assignment</th><th>Runtime · model</th><th>Status</th><th>Duration</th><th>Reported tokens</th><th>Attempts</th><th>Violations</th></tr></thead>
                <tbody>
                  {d.agents.map((a, i) => (
                    <tr key={i}>
                      <td><b>{a.role}</b></td>
                      <td><a href={'#/tasks/' + a.task_ref}>{a.task}</a><br /><small className="muted">{words(a.stage)}{a.repo ? ' · ' + a.repo : ''}</small></td>
                      <td>{a.runtime || '—'}{a.model ? ' · ' + a.model : ''}{a.tier ? <small className="muted"> ({a.tier})</small> : null}</td>
                      <td><Badge s={a.status}>{a.live ? 'running now' : a.status}</Badge></td>
                      <td>{dur(a.duration)}</td>
                      <td>{a.tokens_reported ? num(a.tokens) : <span className="na">not reported</span>}</td>
                      <td>{a.attempts}</td>
                      <td>{a.violations ? <Badge s="failed">{a.violations}</Badge> : '0'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Loading>
        <p className="note">Shown from engine records only. Live reasoning is not available to the dashboard; tokens appear only when the runtime reports them; cost is not reported by this runtime.</p>
      </Card>
      <GuardLog />
    </div>
  );
}

function GuardLog() {
  const q = useQuery({ queryKey: ['guard-log'], queryFn: () => get('/guard-log'), refetchInterval: 15000 });
  return (
    <Card title="Guard log (sensitive commands seen by the host hook)">
      <Loading q={q}>
        {(rows) => !rows.length ? <Empty>No sensitive command recorded.</Empty> : (
          <div className="scrollX">
            <table className="tbl small">
              <thead><tr><th>When</th><th>Agent</th><th>Categories</th><th>Decision</th><th>Command</th></tr></thead>
              <tbody>
                {[...rows].reverse().slice(0, 50).map((e, i) => (
                  <tr key={i}>
                    <td className="nowrap">{when(e.at)}</td><td>{e.agent || <span className="muted">main session</span>}</td>
                    <td>{(e.categories || []).join(', ')}</td><td><Badge s={e.decision === 'blocked' ? 'failed' : 'ready'}>{e.decision}</Badge></td>
                    <td>
                      <code className="clip block" title={e.command}>{e.command}</code>
                      {e.annotations.map((a, k) => <div key={k} className="warn small">Annotation ({when(a.at)}): {a.note}</div>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Loading>
      <p className="note">Entries are never rewritten; corrections are appended as annotations to the original entry.</p>
    </Card>
  );
}

// ---------------- Project knowledge ----------------
function MemoryReview({ m }) {
  const qc = useQueryClient();
  const [shown, setShown] = useState(null);
  const [note, setNote] = useState('');
  const decide = (v) => async () => { await post(`/memory/${m.id}/${v}`, { note }); setShown(null); qc.invalidateQueries({ queryKey: ['knowledge'] }); };
  return (
    <div className="memory">
      <div className="row between">
        <span><b>{m.id}</b> {m.title} <small className="muted">· {m.scope} · from {m.source}</small></span>
        {!shown && <Action run={async () => setShown(await post(`/memory/${m.id}/show`, {}))}>Review</Action>}
      </div>
      {shown && (
        <div className="stack">
          <Md>{shown.body}</Md>
          <p className="note">The decision is bound to exactly this text; if the proposal changes, the engine asks you to review it again.</p>
          <input aria-label={'Note for ' + m.id} placeholder="Note (required)" value={note} onChange={(e) => setNote(e.target.value)} />
          <div className="row">
            <Action className="primary" disabled={!note.trim()} run={decide('approve')}>Approve</Action>
            <Action className="danger" disabled={!note.trim()} run={decide('reject')}>Reject</Action>
          </div>
        </div>
      )}
    </div>
  );
}

function DepGraph({ repo }) {
  const q = useQuery({ queryKey: ['dep', repo], queryFn: () => get('/knowledge/graph/' + repo) });
  return (
    <Loading q={q}>
      {(d) => {
        const by = {};
        d.edges.forEach(([a, b]) => (by[a] ||= []).push(b));
        const internal = Object.keys(by).length;
        return (
          <>
            <p className="small muted">{d.files.length} files at {d.commit ? <code>{String(d.commit).slice(0, 10)}</code> : 'base'} · {d.edges.length} internal imports</p>
            {!internal ? <Empty>No internal imports recorded.</Empty> : (
              <table className="tbl small">
                <thead><tr><th>File</th><th>Imports (internal)</th><th>External</th></tr></thead>
                <tbody>
                  {d.files.filter((f) => by[f] || d.external[f]).map((f) => (
                    <tr key={f}><td><code>{f}</code></td><td>{(by[f] || []).map((x) => <code key={x} className="dep">{x}</code>)}</td><td className="muted">{(d.external[f] || []).join(', ')}</td></tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        );
      }}
    </Loading>
  );
}

export function Knowledge() {
  const q = useQuery({ queryKey: ['knowledge'], queryFn: () => get('/knowledge') });
  const [file, setFile] = useState(null);
  const [repo, setRepo] = useState(null);
  const fq = useQuery({ queryKey: ['kfile', file], queryFn: () => get('/knowledge/files/' + file), enabled: !!file });
  return (
    <div className="page">
      <Loading q={q}>
        {(k) => (
          <>
            <div className="grid2">
              <Card title={`Proposed memory (${k.memory.proposed.length})`}>
                {k.memory.proposed.length ? k.memory.proposed.map((m) => <MemoryReview key={m.id} m={m} />) : <Empty>No proposals waiting for review.</Empty>}
              </Card>
              <Card title={`Approved memory (${k.memory.approved.length})`}>
                {k.memory.approved.length ? <ul className="plain">{k.memory.approved.map((m) => <li key={m.id}><b>{m.id}</b> {m.title} <small className="muted">· {m.scope}</small></li>)}</ul> : <Empty>No approved memory yet.</Empty>}
              </Card>
            </div>
            <Card title="Knowledge files">
              <div className="chips">
                {k.files.map((f) => <button key={f.name} className={file === f.name ? 'chip on' : 'chip'} onClick={() => setFile(f.name)}>{f.name}</button>)}
                {!k.files.length && <Empty>No files in knowledge/.</Empty>}
              </div>
              {file && <Loading q={fq}>{(d) => <Md>{d.text}</Md>}</Loading>}
            </Card>
            <Card title="Repository dependency graph" actions={
              <div className="chips">{k.repositories.map((r) => <button key={r} className={repo === r ? 'chip on' : 'chip'} onClick={() => setRepo(r)}>{r}</button>)}</div>
            }>
              {repo ? <DepGraph repo={repo} /> : <Empty>{k.repositories.length ? 'Pick a repository.' : 'No registered repositories.'}</Empty>}
            </Card>
            <Card title={`Impact reports (${k.impact_reports.length})`}>
              {k.impact_reports.length ? k.impact_reports.map((r) => (
                <details key={r.task_ref + r.stage} className="report">
                  <summary><b>{r.task}</b> <Badge s={r.status} /></summary>
                  <Md>{r.report}</Md>
                </details>
              )) : <Empty>No impact analysis has run yet.</Empty>}
            </Card>
          </>
        )}
      </Loading>
    </div>
  );
}

// ---------------- Analytics ----------------
export function Analytics() {
  const [f, setF] = useState({ since: '', until: '', repo: '', task_type: '', runtime: '' });
  const q = useQuery({ queryKey: ['analytics', f], queryFn: () => get('/analytics' + qs(f)) });
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });
  const dims = q.data?.dimensions || { repositories: [], task_types: [], runtimes: [] };
  return (
    <div className="page">
      <Card title="Filters">
        <div className="row wrap filters">
          <label className="field inline"><span>From</span><input type="date" value={f.since} onChange={set('since')} /></label>
          <label className="field inline"><span>To</span><input type="date" value={f.until} onChange={set('until')} /></label>
          {[['repo', 'Repository', dims.repositories], ['task_type', 'Task type', dims.task_types], ['runtime', 'Runtime', dims.runtimes]].map(([k, l, opts]) => (
            <label key={k} className="field inline"><span>{l}</span>
              <select value={f[k]} onChange={set(k)}><option value="">All</option>{opts.map((o) => <option key={o} value={o}>{o}</option>)}</select>
            </label>
          ))}
        </div>
      </Card>
      <Loading q={q}>
        {(a) => (
          <>
            <p className="note">All figures are computed from engine records for {a.tasks} task(s). “Not available” means there is no measured data; no value is estimated, and no time or money savings are claimed.</p>
            <div className="stats">
              <Metric label="Task success rate" m={a.task_success_rate} format={pct} />
              <Metric label="Completion time (median)" m={a.feature_completion_minutes} field="median" format={(v) => v.toFixed(1) + ' min'} />
              <Metric label="Stage failure rate" m={a.stage_failure_rate} format={pct} />
              <Metric label="First-attempt success" m={a.first_attempt_success_rate} format={pct} />
              <Metric label="Auto-repair success" m={a.auto_repair_success_rate} format={pct} />
              <Metric label="Approval wait (median)" m={a.approval_wait_minutes} field="median" format={(v) => v.toFixed(1) + ' min'} />
              <Metric label="Reported tokens" m={a.reported_tokens} field="total" format={num} />
              <Stat label="Cost" value={<span className="na">not available</span>} hint={a.cost.note} />
            </div>
            <div className="grid2">
              <Card title="Agent duration by role (mean)">
                {Object.keys(a.agent_duration_seconds).length
                  ? <Bars rows={Object.entries(a.agent_duration_seconds).filter(([, m]) => m.available).map(([r, m]) => ({ label: r, value: m.mean }))} format={dur} />
                  : <Empty>No completed agent stages in this selection.</Empty>}
              </Card>
              <Card title="Most frequently failing stages">
                {a.most_failing_stages.length
                  ? <Bars rows={a.most_failing_stages.map((s) => ({ label: `${words(s.stage)} · ${s.task}`, value: s.failures }))} />
                  : <Empty>No stage failures in this selection.</Empty>}
              </Card>
            </div>
          </>
        )}
      </Loading>
    </div>
  );
}

// ---------------- Settings ----------------
export function Settings() {
  const q = useQuery({ queryKey: ['settings'], queryFn: () => get('/settings') });
  return (
    <div className="page">
      <Loading q={q}>
        {(s) => (
          <>
            <Card className="notice"><b>Read-only.</b> {s.why}</Card>
            <div className="grid2">
              <Card title="Repositories">
                {Object.keys(s.repositories).length ? (
                  <table className="tbl small">
                    <thead><tr><th>Name</th><th>Base</th><th>Checks</th><th>Protected</th></tr></thead>
                    <tbody>{Object.entries(s.repositories).map(([n, r]) => (
                      <tr key={n}><td><b>{n}</b><br /><small className="muted">{r.path}</small></td><td>{r.base}</td><td>{Object.keys(r.checks || {}).join(', ')}</td><td>{(r.protected || []).join(', ') || '—'}</td></tr>
                    ))}</tbody>
                  </table>
                ) : <Empty>No registered repositories.</Empty>}
              </Card>
              <Card title="Roles">
                <table className="tbl small">
                  <thead><tr><th>Role</th><th>Writes</th><th>Tools</th><th>Tier</th></tr></thead>
                  <tbody>{Object.entries(s.roles).map(([n, r]) => <tr key={n}><td>{n}</td><td>{r.writes}</td><td>{r.tools.join(', ')}</td><td>{s.selection?.agents?.[n] || s.selection?.default_tier}</td></tr>)}</tbody>
                </table>
              </Card>
              <Card title="Runtimes and model mappings">
                {s.runtimes.map((r) => <p key={r.name} className="small"><b>{r.name}</b>{r.default ? ' (default)' : ''}: {Object.entries(r.models || {}).map(([k, v]) => `${k} → ${v}`).join(' · ')}<br /><span className="muted">{r.capabilities.join(', ')}</span></p>)}
              </Card>
              <Card title="Governance">
                <p className="small muted">Stages run one at a time.</p>
                <Pre>{JSON.stringify(s.governance, null, 2)}</Pre>
              </Card>
              <Card title="Budgets"><Pre>{JSON.stringify(s.budgets, null, 2)}</Pre></Card>
              <Card title="Role skills">
                {s.skills?.error ? <p className="small">{s.skills.error}</p>
                  : Object.keys(s.skills || {}).length ? <dl className="kv">{Object.entries(s.skills).map(([role, names]) => [<dt key={role}>{role}</dt>, <dd key={role + '-v'}>{names.join(', ')}</dd>])}</dl>
                  : <p className="small muted">None assigned. Add skills/&lt;name&gt;.md and list it under skills: in factory.local.yaml.</p>}
              </Card>
              <Card title="Protected paths">
                <h4>Blocked everywhere</h4>
                <ul className="plain small">{s.protected_paths.blocked_paths.map((p) => <li key={p}><code>{p}</code></li>)}</ul>
                <h4>Per repository</h4>
                <Pre>{JSON.stringify(s.protected_paths.per_repository, null, 2)}</Pre>
              </Card>
              <Card title="Workflows">
                <ul className="plain small">{Object.entries(s.workflows).map(([w, r]) => <li key={w}><code>{w}</code>: {r.join(', ')}</li>)}</ul>
              </Card>
            </div>
          </>
        )}
      </Loading>
    </div>
  );
}
