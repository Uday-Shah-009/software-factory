import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { get, post } from './api.js';
import { WorkflowGraph, StageDrawer } from './Graph.jsx';
import { GithubRepos } from './Github.jsx';
import { Action, Badge, Card, Empty, Loading, Md, Pre, Stat, ago, dur, num, when, words } from './ui.jsx';

export const INTENTS = [
  ['auto', 'Let intake decide'], ['new-feature', 'Feature'], ['bug-fix', 'Bug fix'], ['spec-only', 'Spec only'],
  ['refactor', 'Refactor'], ['performance', 'Performance'], ['modification', 'Change to an existing feature'],
];
const intentLabel = (i) => (INTENTS.find(([k]) => k === i) || [i, i || 'workflow'])[1];

export function Progress({ t }) {
  const pct = t.stages ? Math.round((100 * t.completed) / t.stages) : 0;
  return (
    <span className="progress" title={`${t.completed} of ${t.stages} stages complete`}>
      <span style={{ width: pct + '%' }} />
    </span>
  );
}

export function TaskRow({ t }) {
  return (
    <a className="taskRow" href={'#/tasks/' + t.id}>
      <div className="taskMain">
        <b>{t.title}</b>
        <small>{intentLabel(t.intent)} · {t.repos.join(', ') || 'no repository'} · {t.pending_action}</small>
      </div>
      <Progress t={t} />
      <span className="muted small nowrap">{t.completed}/{t.stages}</span>
      <Badge s={t.status} />
    </a>
  );
}

function SubmitRequest({ runtimes }) {
  const qc = useQueryClient();
  const [text, setText] = useState('');
  const [intent, setIntent] = useState('auto');
  const [done, setDone] = useState(null);
  const live = runtimes?.runtimes?.find((r) => r.connection === 'executing');
  return (
    <Card title="New request">
      <form onSubmit={(e) => e.preventDefault()} className="stack">
        <label className="field">
          <span>Describe the change in plain language</span>
          <textarea rows={4} maxLength={4000} value={text} onChange={(e) => setText(e.target.value)}
            placeholder="e.g. Let users set a due date on a todo and sort the list by it" />
        </label>
        <div className="row wrap">
          <label className="field inline">
            <span>Type</span>
            <select value={intent} onChange={(e) => setIntent(e.target.value)}>
              {INTENTS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </label>
          <Action className="primary" disabled={!text.trim()} run={async () => {
            const r = await post('/requests', { text, intent });
            setDone(r); setText(''); qc.invalidateQueries({ queryKey: ['requests'] });
          }}>Queue request</Action>
        </div>
      </form>
      <p className="note">
        The dashboard cannot start agents. Requests wait in the inbox until a runtime session picks them up
        (<code>/factory inbox</code> in Claude Code), where intake asks any open questions and the engine starts the task.
        {' '}Runtime: <b>{live ? 'executing a factory stage now' : 'no live connection'}</b>.
      </p>
      {done && <p className="ok small" role="status">Queued as request #{done.id} ({intentLabel(done.intent)}).</p>}
    </Card>
  );
}

function Requests() {
  const q = useQuery({ queryKey: ['requests'], queryFn: () => get('/requests'), refetchInterval: 5000 });
  return (
    <Card title="Request inbox">
      <Loading q={q}>
        {(rs) => !rs.length ? <Empty>No requests submitted from the dashboard yet.</Empty> : (
          <table className="tbl">
            <thead><tr><th>#</th><th>Request</th><th>Type</th><th>Status</th><th>Submitted</th><th>Outcome</th></tr></thead>
            <tbody>
              {rs.map((r) => (
                <tr key={r.id}>
                  <td>{r.id}</td><td className="clip" title={r.text}>{r.text}</td><td>{intentLabel(r.intent)}</td>
                  <td><Badge s={r.status} /></td><td>{ago(r.created)}</td>
                  <td className="small">{r.task_id || ''} {r.note || (r.runtime ? 'taken by ' + r.runtime : '')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Loading>
    </Card>
  );
}

export function TasksPage({ route }) {
  const tasks = useQuery({ queryKey: ['tasks'], queryFn: () => get('/tasks'), refetchInterval: 5000 });
  const runtimes = useQuery({ queryKey: ['runtimes'], queryFn: () => get('/runtimes'), refetchInterval: 10000 });
  const [filter, setFilter] = useState('all');
  if (route[1]) return <TaskDetail taskRef={route[1]} tab={route[2] || 'progress'} />;
  return (
    <div className="page">
      <div className="grid2">
        <SubmitRequest runtimes={runtimes.data} />
        <Requests />
      </div>
      <Card title="Tasks" actions={
        <div className="seg" role="tablist">
          {['all', 'active', 'paused', 'blocked', 'completed', 'cancelled'].map((s) => (
            <button key={s} role="tab" aria-selected={filter === s} className={filter === s ? 'on' : ''} onClick={() => setFilter(s)}>{s}</button>
          ))}
        </div>
      }>
        <Loading q={tasks}>
          {(ts) => {
            const list = ts.filter((t) => filter === 'all' || t.status === filter);
            return list.length ? <div className="list">{list.map((t) => <TaskRow key={t.id} t={t} />)}</div> : <Empty>No tasks here.</Empty>;
          }}
        </Loading>
      </Card>
    </div>
  );
}

const TABS = [['progress', 'Progress'], ['workflow', 'Workflow'], ['quality', 'Quality'], ['outputs', 'Outputs'], ['spec', 'Spec'],
  ['github', 'GitHub'], ['budget', 'Budget'], ['activity', 'Activity']];

function TaskDetail({ taskRef, tab }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['task', taskRef], queryFn: () => get('/tasks/' + taskRef), refetchInterval: 4000 });
  const refresh = (data) => { if (data?.id) qc.setQueryData(['task', taskRef], data); qc.invalidateQueries(); };
  return (
    <div className="page">
      <a className="back" href="#/tasks">← All tasks</a>
      <Loading q={q}>
        {(t) => (
          <>
            <header className="taskHead">
              <div>
                <h2>{t.title}</h2>
                <p className="muted">
                  {intentLabel(t.intent)} · workflow {t.workflow} · {t.repos.join(', ') || 'no repository'} · runtime {t.runtime || '—'} · created {when(t.created)}
                </p>
              </div>
              <div className="headRight">
                <Badge s={t.status} />
                <span className="pending">{t.pending_action}</span>
              </div>
            </header>
            <ReviewTrack t={t} />
            {t.blockers?.length > 0 && (
              <div className="card blockers" role="alert">
                <b>Needs the operator: exceptional blocker</b>
                <ul className="plain small">{t.blockers.map((b, i) => <li key={i}><b>{words(b.stage)}</b>: {b.reason}</li>)}</ul>
              </div>
            )}
            <Controls t={t} onDone={refresh} />
            {t.approvals.length > 0 && <CheckpointPanel t={t} onDone={refresh} />}
            <nav className="tabs" role="tablist">
              {TABS.map(([k, l]) => (
                <a key={k} role="tab" aria-selected={tab === k} className={tab === k ? 'on' : ''} href={`#/tasks/${taskRef}/${k}`}>{l}</a>
              ))}
            </nav>
            {tab === 'progress' && <StageList t={t} />}
            {tab === 'workflow' && <Card><WorkflowGraph taskRef={taskRef} /></Card>}
            {tab === 'quality' && <Quality taskRef={taskRef} />}
            {tab === 'outputs' && <Outputs t={t} />}
            {tab === 'spec' && <Card title="Specification"><Md>{t.spec}</Md></Card>}
            {tab === 'github' && <GithubRepos taskRef={taskRef} />}
            {tab === 'budget' && <Budget b={t.budget} avg={t.avg_tokens} />}
            {tab === 'activity' && <Activity events={t.events} />}
          </>
        )}
      </Loading>
    </div>
  );
}

// Every control is an engine transition; a disabled button shows the engine's reason.
function Controls({ t, onDone }) {
  const [cancelling, setCancelling] = useState(false);
  const [reason, setReason] = useState('');
  const why = (r) => (r ? 'Not available: task ' + r : undefined);
  return (
    <div className="controls">
      {t.status !== 'paused' ? (
        <Action disabled={!!t.can.pause} title={why(t.can.pause)} run={async () => onDone(await post(`/tasks/${t.id}/pause`, {}))}>Pause</Action>
      ) : (
        <Action className="primary" disabled={!!t.can.resume} title={why(t.can.resume)} run={async () => onDone(await post(`/tasks/${t.id}/resume`, {}))}>Resume</Action>
      )}
      {t.can.retry.map((s) => (
        <Action key={s} run={async () => onDone(await post(`/tasks/${t.id}/stages/${s}/retry`, {}))}>Retry {words(s)}</Action>
      ))}
      {!cancelling ? (
        <button className="danger ghost" disabled={!!t.can.cancel} title={why(t.can.cancel)} onClick={() => setCancelling(true)}>Cancel task…</button>
      ) : (
        <span className="cancelBox">
          <input aria-label="Reason for cancelling" placeholder="Reason (required)" value={reason} onChange={(e) => setReason(e.target.value)} />
          <Action className="danger" disabled={!reason.trim()} confirm={`Cancel "${t.title}"? This cannot be undone; nothing is deleted.`}
            run={async () => { onDone(await post(`/tasks/${t.id}/cancel`, { note: reason })); setCancelling(false); }}>Confirm cancel</Action>
          <button className="ghost" onClick={() => setCancelling(false)}>Keep</button>
        </span>
      )}
      <span className="muted small controlsNote">Pause stops new stages; a running stage may finish. Agents run in your runtime session, not here.</span>
    </div>
  );
}

const REVIEW = { plan: 'Review 1 of 2 · Plan', final: 'Review 2 of 2 · Final approval' };

// The two normal human review points, and the autonomous stretch between them.
function ReviewTrack({ t }) {
  const plan = t.reviews?.find((r) => r.kind === 'plan');
  const final = t.reviews?.find((r) => r.kind === 'final');
  if (!plan && !final) return null;
  const extra = t.stages.filter((s) => s.type === 'approval' && !s.review).length;
  const between = plan ? t.stages.slice(t.stages.findIndex((s) => s.id === plan.stage) + 1).filter((s) => !s.review) : [];
  const doneBetween = between.filter((s) => s.status === 'completed').length;
  // the engine refuses the final approval until every other stage has passed: say how far that is
  const open = final ? t.stages.filter((s) => s.id !== final.stage && s.status !== 'completed').length : 0;
  const state = (r) => !r ? 'not in this workflow' : r.status === 'ready' ? 'waiting for you' : r.status === 'completed' ? 'approved'
    : r === final ? `not eligible yet: ${open} gate${open === 1 ? '' : 's'} not passed` : r.status;
  const step = (label, r) => (
    <div className={'reviewStep ' + (r?.status || 'pending')}>
      <span className="reviewDot" aria-hidden="true">{r?.status === 'completed' ? '✓' : r?.status === 'ready' ? '●' : '○'}</span>
      <span><b>{label}</b><small>{state(r)}</small></span>
    </div>
  );
  return (
    <div className="reviewTrack" aria-label="Human review points">
      {step(REVIEW.plan, plan)}
      <div className="reviewAuto">
        <b>Autonomous</b>
        <small>implementation, migration, tests, reviews, repairs · {doneBetween}/{between.length} stages{extra ? ` · ${extra} extra approval gate(s) configured` : ''}</small>
      </div>
      {step(REVIEW.final, final)}
    </div>
  );
}

function CheckpointPanel({ t, onDone }) {
  const [shown, setShown] = useState(null);
  const [note, setNote] = useState('');
  const decide = (verdict) => async () => {
    onDone(await post(`/tasks/${t.id}/checkpoint/decide`, { verdict, note, stage: shown.stage, presented_at: shown.presented_at }));
    setShown(null); setNote('');
  };
  return (
    <Card title={(REVIEW[t.stages.find((s) => s.id === t.approvals[0])?.review] || 'Checkpoint') + ': ' + words(t.approvals[0])} className="checkpoint">
      {!shown ? (
        <>
          <p>This task is waiting for a human decision. Present the checkpoint to see exactly what it covers; the decision is bound to that presentation.</p>
          <Action className="primary" run={async () => setShown(await post(`/tasks/${t.id}/checkpoint/present`, {}))}>Present checkpoint for review</Action>
        </>
      ) : (
        <>
          <p>Presented {when(shown.presented_at)}. Completed stages covered: <b>{(shown.completed || []).map((c) => words(c.stage) + (c.attempt > 1 ? ' (attempt ' + c.attempt + ')' : '')).join(', ') || 'none'}</b>. Automatic repairs: <b>{shown.repairs}</b>.</p>
          <p className="note">Review the evidence in the Outputs, Quality and GitHub tabs before deciding. If anything changes after this presentation, the engine rejects the decision as stale.</p>
          {t.review_report?.markdown && (
            <details className="reviewReport" open>
              <summary>{t.review_report.review === 'final' ? 'Final report' : t.review_report.review === 'plan' ? 'Impact report and consolidated plan' : 'Evidence'}</summary>
              <Md>{t.review_report.markdown}</Md>
            </details>
          )}
          <label className="field">
            <span>Note (required; for a rejection, the rework feedback)</span>
            <textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          <div className="row">
            <Action className="primary" disabled={!note.trim()} run={decide('approve')}>Approve</Action>
            <Action className="danger" disabled={!note.trim()} run={decide('reject')}>Reject</Action>
          </div>
        </>
      )}
    </Card>
  );
}

function StageList({ t }) {
  const [pick, setPick] = useState(null);
  return (
    <Card>
      <div className="stages">
        {t.stages.map((s, i) => (
          <button key={s.id} className={'stageRow ' + s.status} onClick={() => setPick(s.id)}>
            <span className="node" aria-hidden="true">{s.status === 'completed' ? '✓' : s.status === 'failed' ? '!' : i + 1}</span>
            <span className="stageName">
              <b>{words(s.id)}</b>
              <small>{s.review ? REVIEW[s.review] : s.check === 'db-prereq' ? 'Database prerequisites (engine)' : s.check === 'db-migrate' ? 'Local test migration (engine, plan-bound)' : s.agent || s.check || 'Extra approval gate'}{s.repo ? ' · ' + s.repo : ''}{s.attempt > 1 ? ' · attempt ' + s.attempt : ''}</small>
            </span>
            <span className="muted small">{s.usage?.stage_seconds != null ? dur(s.usage.stage_seconds) : ''}</span>
            <Badge s={s.status} />
          </button>
        ))}
      </div>
      {t.repairs.length > 0 && (
        <>
          <h4>Automatic repairs</h4>
          <ul className="plain small">
            {t.repairs.map((r, i) => <li key={i}>Round {r.round}: {words(r.stage)} → {words(r.target) || "operator"} · {r.category} · {r.decision} ({r.outcome})</li>)}
          </ul>
        </>
      )}
      <StageDrawer taskRef={t.id} stage={pick} onClose={() => setPick(null)} />
    </Card>
  );
}

function Outputs({ t }) {
  const done = t.stages.filter((s) => s.output);
  if (!done.length) return <Card><Empty>No stage has recorded evidence yet.</Empty></Card>;
  return done.map((s) => (
    <Card key={s.id} title={words(s.id)} actions={<Badge s={s.status} />}>
      {s.type === 'command' ? <Pre>{s.output}</Pre> : <Md>{s.output}</Md>}
    </Card>
  ));
}

export function Quality({ taskRef }) {
  const q = useQuery({ queryKey: ['quality', taskRef], queryFn: () => get(`/tasks/${taskRef}/quality`), refetchInterval: 6000 });
  const [open, setOpen] = useState(null);
  const groups = [['database', 'Database'], ['tests', 'Backend and frontend tests'], ['integration', 'Integration'], ['browser', 'Browser checks'], ['reviews', 'Reviews']];
  return (
    <Loading q={q}>
      {(d) => (
        <div className="grid2">
          {groups.map(([k, l]) => (
            <Card key={k} title={l}>
              {!d.groups[k]?.length ? <Empty>No stage of this workflow runs one.</Empty> : d.groups[k].map((c, i) => (
                <div key={i} className="check">
                  <button className="checkHead" onClick={() => setOpen(open === k + i ? null : k + i)} aria-expanded={open === k + i}>
                    <span>{c.label}{c.attempt > 1 ? ` (attempt ${c.attempt})` : ''}{c.rerun_pending ? ' · rerun pending' : ''}</span>
                    <Badge s={c.status} />
                  </button>
                  {open === k + i && <Pre>{c.evidence || 'No evidence recorded.'}</Pre>}
                </div>
              ))}
            </Card>
          ))}
          <Card title="Acceptance criteria" actions={<Badge s={d.acceptance.status} />}>
            {d.acceptance.criteria.length ? <ul className="plain">{d.acceptance.criteria.map((c, i) => <li key={i}>{c}</li>)}</ul> : <Empty>The spec lists none.</Empty>}
            <p className="note">{d.acceptance.note}</p>
          </Card>
          <Card title="Repair history">
            {d.repairs.length ? <ul className="plain small">{d.repairs.map((r, i) => <li key={i}><b>{words(r.stage)}</b> round {r.round}: {r.category} → {r.decision}, {r.outcome}. <span className="muted">{r.reason}</span></li>)}</ul> : <Empty>No automatic repairs.</Empty>}
          </Card>
        </div>
      )}
    </Loading>
  );
}

export function Budget({ b, avg }) {
  if (!b?.governed) return <Card><Empty>This task predates budgets (ungoverned run); nothing is metered.</Empty></Card>;
  return (
    <Card title={'Budget · ' + (b.runtime || 'runtime')}>
      <table className="tbl">
        <thead><tr><th>Budget</th><th>Used</th><th>Limit</th><th>Enforcement</th><th></th></tr></thead>
        <tbody>
          {b.budgets.map((x) => (
            <tr key={x.budget}>
              <td>{words(x.budget)}{x.scope ? <small className="muted"> ({x.scope})</small> : null}</td>
              <td>{x.metered === false ? <span className="na">not metered</span> : num(x.used)}</td>
              <td>{num(x.limit)}</td>
              <td>{x.enforcement}</td>
              <td>
                {x.exhausted && <Badge s="failed">exhausted</Badge>}
                {x.overshoot && (
                  <span className="warn small">
                    {x.in_flight.length} agent(s) in flight: may overshoot{x.overshoot.estimate != null ? ` by ~${num(x.overshoot.estimate)} (estimate)` : ''}
                  </span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="note">
        Tokens are reported by the runtime when an agent finishes, so agents still running can take usage past a limit.
        Overshoot figures are estimates ({avg?.samples ? `average of ${avg.samples} reported invocations` : 'no measured average yet'}), not measurements.
      </p>
    </Card>
  );
}

function Activity({ events }) {
  return (
    <Card title="Activity">
      <ol className="timeline">
        {[...events].reverse().map((e) => (
          <li key={e.seq}>
            <time>{when(e.at)}</time>
            <b>{words(e.event)}</b>{e.stage ? <span className="muted"> · {words(e.stage)}</span> : null}
            {e.detail && <span className="detail">{typeof e.detail === 'string' ? e.detail : JSON.stringify(e.detail)}</span>}
          </li>
        ))}
      </ol>
    </Card>
  );
}

export { Stat };
