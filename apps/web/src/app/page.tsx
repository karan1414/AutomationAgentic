'use client';

import { useRef, useState, type FormEvent } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  ChevronRight,
  Eye,
  EyeOff,
  GitBranch,
  KeyRound,
  Layers,
  LogOut,
  Plus,
  ShieldCheck,
} from 'lucide-react';
import { client, message, type Capabilities, type Client, type Project } from '../api';
import { ConnectForm } from './settings';
import { Workspace } from './workspace';
import { Blueprint } from './blueprint';

function Brand() {
  return (
    <span className="brand">
      <span>
        <Layers size={22} strokeWidth={2.4} />
      </span>
      AutomationAgentic
    </span>
  );
}

type Session = { api: Client; capabilities: Capabilities; projects: Project[] };

export default function Home() {
  const [session, setSession] = useState<Session>();
  const [selected, setSelected] = useState<Project>();
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [visible, setVisible] = useState(false);
  const [error, setError] = useState('');
  const epoch = useRef(0);

  function logout(reason = '') {
    ++epoch.current;
    setSession(undefined);
    setSelected(undefined);
    setAdding(false);
    setError(reason);
  }

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const token = String(new FormData(event.currentTarget).get('token')).trim();
    event.currentTarget.reset();
    setVisible(false);
    setError('');
    if (!token) return setError('Enter an application token.');
    setBusy(true);
    const attempt = ++epoch.current;
    const api = client(token, () => {
      if (attempt === epoch.current)
        logout('Invalid or expired application token. Please sign in again.');
    });
    try {
      const [capabilities, projects] = await Promise.all([api.capabilities(), api.projects()]);
      if (attempt === epoch.current) setSession({ api, projects, capabilities });
    } catch (e) {
      if (attempt === epoch.current) setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  if (!session)
    return (
      <main className="signIn">
        <section className="login">
          <Brand />
          <form method="post" onSubmit={login} autoComplete="off" className="stack">
            <div>
              <h1>Sign in to your workspace</h1>
              <p>Enter your application token to access your projects.</p>
            </div>
            <label htmlFor="token">Application token</label>
            <div className="password">
              <KeyRound size={18} />
              <input
                id="token"
                name="token"
                type={visible ? 'text' : 'password'}
                placeholder="Paste your token"
                autoComplete="off"
                spellCheck={false}
                required
              />
              <button
                type="button"
                aria-label={visible ? 'Hide token' : 'Show token'}
                className="quiet"
                onClick={() => setVisible(!visible)}
              >
                {visible ? <EyeOff /> : <Eye />}
              </button>
            </div>
            {error && <div role="alert">{error}</div>}
            <button disabled={busy}>
              {busy ? 'Signing in…' : 'Sign in'}
              <ArrowRight />
            </button>
            <details>
              <summary>Which token should I use?</summary>
              <p>
                Use the application JWT issued by your server administrator. You’ll enter your GitHub
                token separately when connecting a repository.
              </p>
            </details>
          </form>
          <small>
            <ShieldCheck size={16} /> Your token stays in memory until you refresh or sign out.
          </small>
        </section>
        <aside className="visual">
          <Blueprint />
          <div>
            <h2>From test case to pull request.</h2>
            <p>Turn scenarios into Playwright tests that follow your repository’s conventions.</p>
          </div>
        </aside>
      </main>
    );

  const { api, capabilities, projects } = session;
  const sessionEpoch = epoch.current;
  function home() {
    setSelected(undefined);
    setAdding(false);
    setError('');
    api
      .projects()
      .then((items) => setSession((prev) => (prev?.api === api ? { ...prev, projects: items } : prev)))
      .catch((e) => {
        if (sessionEpoch === epoch.current) setError(message(e));
      });
  }

  return (
    <>
      <header>
        <div className="wrap row">
          <Brand />
          <button className="quiet" onClick={() => logout()}>
            <LogOut />
            Sign out
          </button>
        </div>
      </header>
      <main className="wrap">
        {(selected || adding) && (
          <button className="quiet back" onClick={home}>
            <ArrowLeft /> All projects
          </button>
        )}
        {error && <div role="alert">{error}</div>}
        {selected ? (
          <Workspace key={selected.id} api={api} initial={selected} />
        ) : adding ? (
          <ConnectForm
            api={api}
            capabilities={capabilities}
            onConnect={(item) => {
              if (sessionEpoch === epoch.current) setSelected(item);
            }}
            cancel={home}
          />
        ) : (
          <>
            <div className="row pageTitle">
              <div>
                <h1>Projects</h1>
                <p>Manage your repositories, test conventions and runs.</p>
              </div>
              <button onClick={() => setAdding(true)}>
                <Plus />
                New project
              </button>
            </div>
            {!projects.length ? (
              <section className="panel empty">
                <span className="symbol">
                  <GitBranch />
                </span>
                <h2>Connect your first repository</h2>
                <p>We’ll analyse the code and propose testing conventions for you to review.</p>
                <button className="outline" onClick={() => setAdding(true)}>
                  Connect repository
                  <ArrowRight />
                </button>
              </section>
            ) : (
              <div className="projectList">
                {projects.map((project) => (
                  <button
                    className="panel project"
                    key={project.id}
                    onClick={() => setSelected(project)}
                  >
                    <span className="symbol">
                      <GitBranch />
                    </span>
                    <span>
                      <strong>{project.name}</strong>
                      <small>
                        {project.repository_url.slice(19)} · {project.base_branch}
                      </small>
                    </span>
                    <span className="badge">
                      {project.active_version
                        ? 'Active v' + project.active_version
                        : project.latest_version
                          ? 'Review rules'
                          : 'Setting up'}
                    </span>
                    <ChevronRight />
                  </button>
                ))}
              </div>
            )}
          </>
        )}
      </main>
    </>
  );
}
