import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { get, post } from './api.js';
import { Action, Badge, Card, Empty, Loading, when } from './ui.jsx';

// v is the engine's publishing event ({at, detail: {sha, ...}}) or null.
const pill = (v, yes) => (v ? <><Badge s="completed">{yes}</Badge> <code>{(v.detail?.sha || '').slice(0, 10)}</code> <span className="muted small">{when(v.at)}</span></> : <Badge s="pending">not yet</Badge>);

export function GithubRepos({ taskRef }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['github', taskRef], queryFn: () => get(`/tasks/${taskRef}/github`), refetchInterval: 15000 });
  return (
    <Loading q={q}>
      {(d) => (
        <>
          <p className="note">
            Commits, pushes and pull requests are operator commands in your runtime session (<code>/factory commit|push|pr</code>);
            push and pull requests also need a grant you create in your own terminal. The dashboard never writes to a remote and nothing is ever merged.
          </p>
          {!d.repos.length && <Card><Empty>This task has no repository worktrees.</Empty></Card>}
          {d.repos.map((r) => (
            <Card key={r.repo} title={r.repo} actions={r.pull_request && (
              <Action title="Read-only status refresh from the forge" run={async () => { await post(`/tasks/${taskRef}/pull-requests/refresh`, {}); qc.invalidateQueries({ queryKey: ['github', taskRef] }); }}>
                Refresh PR status
              </Action>
            )}>
              <dl className="kv">
                <dt>Working branch</dt><dd><code>{r.branch || '—'}</code></dd>
                <dt>Base</dt><dd><code>{r.base || '—'}</code>{r.base_commit ? <span className="muted small"> @ {r.base_commit.slice(0, 10)}</span> : null}</dd>
                <dt>Remote</dt><dd>{r.remote || <span className="muted">none configured</span>}{r.forge ? ' · ' + r.forge : ''}</dd>
                <dt>Commit</dt><dd>{pill(r.commit, 'committed')}</dd>
                <dt>Pushed</dt><dd>{pill(r.pushed, 'pushed')}</dd>
                <dt>Pull request</dt>
                <dd>
                  {r.pull_request ? (
                    <>
                      <a href={r.pull_request.url} target="_blank" rel="noreferrer noopener">#{r.pull_request.number}</a>{' '}
                      <Badge s={r.pull_request.state === 'OPEN' ? 'running' : r.pull_request.state === 'MERGED' ? 'completed' : 'idle'}>{r.pull_request.state}</Badge>
                      {r.pull_request.draft ? <Badge s="pending">draft</Badge> : null}
                      <span className="muted small"> updated {when(r.pull_request.updated_at)}</span>
                    </>
                  ) : <span className="muted">none</span>}
                </dd>
                {r.pull_request && (
                  <>
                    <dt>CI checks</dt>
                    <dd>
                      {r.pull_request.checks?.total ? (
                        <>
                          <span className="small">{r.pull_request.checks.passed} passed · {r.pull_request.checks.failed} failed · {r.pull_request.checks.pending} pending</span>
                          <div className="chips">{r.pull_request.checks.items.map((c, i) => <Badge key={i} s={c.result === 'passed' ? 'completed' : c.result === 'failed' ? 'failed' : 'running'}>{c.name}</Badge>)}</div>
                        </>
                      ) : <span className="muted">no checks reported (refresh to read them)</span>}
                    </dd>
                    <dt>Review</dt><dd>{r.pull_request.review || <span className="muted">no review decision reported</span>}</dd>
                  </>
                )}
              </dl>
              <h4>Changed files ({r.changed_files.length})</h4>
              {r.changed_files.length ? (
                <ul className="files">{r.changed_files.map((c) => <li key={c.path}><code className={'gs gs' + c.status.replace('??', 'U')}>{c.status}</code> {c.path}</li>)}</ul>
              ) : <Empty>No changes against the base.</Empty>}
              <p className="muted small">{r.next}</p>
            </Card>
          ))}
        </>
      )}
    </Loading>
  );
}

export function GithubPage({ tasks }) {
  const [pick, setPick] = useState(null);
  const withRepos = (tasks || []).filter((t) => t.repos.length);
  const ref = pick || withRepos[0]?.id;
  return (
    <div className="page">
      <Card title="Task">
        {withRepos.length ? (
          <select aria-label="Task" value={ref} onChange={(e) => setPick(e.target.value)}>
            {withRepos.map((t) => <option key={t.id} value={t.id}>{t.title} ({t.status})</option>)}
          </select>
        ) : <Empty>No task has repository worktrees yet.</Empty>}
      </Card>
      {ref && <GithubRepos taskRef={ref} />}
    </div>
  );
}
