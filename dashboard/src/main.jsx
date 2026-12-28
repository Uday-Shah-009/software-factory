import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { get } from './api.js';
import { GithubPage } from './Github.jsx';
import { Agents, Analytics, Knowledge, Overview, Settings, Workflows } from './Pages.jsx';
import { TasksPage } from './Tasks.jsx';
import './style.css';

const NAV = [
  ['overview', 'Overview', '◉'], ['tasks', 'Tasks', '☰'], ['workflows', 'Workflows', '⇉'], ['agents', 'Agents', '◎'],
  ['knowledge', 'Project Knowledge', '❖'], ['github', 'GitHub', '⎇'], ['analytics', 'Analytics', '▤'], ['settings', 'Settings', '⚙'],
];

const parse = () => (location.hash.replace(/^#\/?/, '') || 'overview').split('/');

function useRoute() {
  const [route, setRoute] = useState(parse);
  useEffect(() => {
    const on = () => { setRoute(parse()); window.scrollTo(0, 0); };
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return route;
}

// Theme: the operator's explicit choice wins, otherwise the OS preference.
function useTheme() {
  const [theme, setTheme] = useState(() => localStorage.getItem('factory-theme') || 'system');
  useEffect(() => {
    const dark = theme === 'dark' || (theme === 'system' && matchMedia('(prefers-color-scheme: dark)').matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    localStorage.setItem('factory-theme', theme);
  }, [theme]);
  return [theme, setTheme];
}

function Connection() {
  const q = useQuery({ queryKey: ['runtimes'], queryFn: () => get('/runtimes'), refetchInterval: 10000 });
  if (q.isError) return <span className="conn bad" role="status">API unreachable</span>;
  const r = q.data?.runtimes?.find((x) => x.default) || q.data?.runtimes?.[0];
  if (!r) return <span className="conn idle" role="status">No runtime configured</span>;
  const live = r.connection === 'executing';
  return (
    <span className={'conn ' + (live ? 'run' : 'idle')} role="status" title={r.connection_detail}>
      <i />{r.name}: {live ? `executing ${r.running.length} stage(s)` : 'no live connection'}
    </span>
  );
}

function App() {
  const route = useRoute();
  const [theme, setTheme] = useTheme();
  const [menu, setMenu] = useState(false);
  const tasks = useQuery({ queryKey: ['tasks'], queryFn: () => get('/tasks'), refetchInterval: 5000 });
  const overview = useQuery({ queryKey: ['overview'], queryFn: () => get('/overview'), refetchInterval: 5000 });
  const page = NAV.some(([k]) => k === route[0]) ? route[0] : 'overview';
  const title = NAV.find(([k]) => k === page)[1];
  const approvals = overview.data?.approvals.length || 0;
  useEffect(() => { document.title = title + ' · Software Factory'; setMenu(false); }, [title, route.join('/')]);
  return (
    <div className="shell">
      <aside className={'nav ' + (menu ? 'open' : '')}>
        <div className="brand"><span className="mark">SF</span><div>Software Factory<small>Developer control centre</small></div></div>
        <nav aria-label="Sections">
          {NAV.map(([k, label, icon]) => (
            <a key={k} href={'#/' + k} className={page === k ? 'on' : ''} aria-current={page === k ? 'page' : undefined}>
              <span className="icon" aria-hidden="true">{icon}</span>{label}
              {k === 'tasks' && approvals > 0 && <span className="count" title="Pending approvals">{approvals}</span>}
            </a>
          ))}
        </nav>
        <p className="navFoot">Local only · the engine owns every state change</p>
      </aside>
      <div className="main">
        <header className="top">
          <button className="ghost menuBtn" aria-label="Menu" aria-expanded={menu} onClick={() => setMenu(!menu)}>☰</button>
          <h1>{title}</h1>
          <div className="topRight">
            <Connection />
            <div className="seg" role="radiogroup" aria-label="Theme">
              {['light', 'system', 'dark'].map((t) => (
                <button key={t} role="radio" aria-checked={theme === t} className={theme === t ? 'on' : ''} onClick={() => setTheme(t)}>{t}</button>
              ))}
            </div>
          </div>
        </header>
        {page === 'overview' && <Overview />}
        {page === 'tasks' && <TasksPage route={route} />}
        {page === 'workflows' && <Workflows route={route} tasks={tasks.data} />}
        {page === 'agents' && <Agents />}
        {page === 'knowledge' && <Knowledge />}
        {page === 'github' && <GithubPage tasks={tasks.data} />}
        {page === 'analytics' && <Analytics />}
        {page === 'settings' && <Settings />}
      </div>
    </div>
  );
}

const client = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: true } } });
createRoot(document.getElementById('root')).render(<QueryClientProvider client={client}><App /></QueryClientProvider>);
