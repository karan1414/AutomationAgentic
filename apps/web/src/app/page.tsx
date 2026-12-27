'use client';

import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  ChevronRight,
  GitBranch,
  Layers,
  LogOut,
  Plus,
  ShieldCheck,
} from 'lucide-react';
import { client, message, readSession, readSignInMode, requestEmailLink, type Capabilities, type Client, type Project } from '../api';
import { setupReturn } from './github';
import { ConnectForm } from './settings';
import { HostedConnect } from './hosted-settings';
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

type WorkspaceSession = { login: string; api: Client; capabilities: Capabilities; projects: Project[] };

function loginError(code: string | null) {
  switch (code) {
    case null: return '';
    case 'email_expired': return 'This link expired or was opened in a different browser. Request a new link.';
    case 'email_forbidden': return 'This email address is not invited to the workspace.';
    case 'denied': return 'GitHub sign-in was cancelled. You can try again when you’re ready.';
    case 'expired': return 'Your sign-in link expired. Start again with GitHub.';
    case 'forbidden': return 'This GitHub account does not have workspace access. Contact your administrator.';
    case 'unconfigured': return 'GitHub sign-in is not configured. Contact your administrator.';
    default: return 'GitHub sign-in failed. Please try again.';
  }
}

export default function Home() {
  const [session, setSession] = useState<WorkspaceSession>();
  const [selected, setSelected] = useState<Project>();
  const [adding, setAdding] = useState(false);
  const [restoring, setRestoring] = useState(true);
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [mode, setMode] = useState<'email' | 'github'>('github');
  const epoch = useRef(0);

  function clearSession(reason = '') {
    setSigningOut(false);
    setRestoring(false);
    ++epoch.current;
    setSession(undefined);
    setSelected(undefined);
    setAdding(false);
    setError(reason);
    setNotice('');
  }

  useEffect(() => {
    const attempt = ++epoch.current;
    const controller = new AbortController();
    async function restore() {
      const params = new URLSearchParams(window.location.search);
      const authError = params.get('auth_error');
      const installation = params.get('installation');
      try {
        const identity = await readSession(controller.signal);
        if (attempt !== epoch.current) return;
        if (authError !== null) {
          window.history.replaceState(null, '', '/');
          setError(loginError(authError));
        }
        if (!identity) {
          const signInMode = await readSignInMode(controller.signal);
          if (attempt === epoch.current) setMode(signInMode);
          return;
        }
        if (identity.email_signin) setMode('email');
        const api = client(identity.csrf_token, () => {
          if (attempt === epoch.current)
            clearSession('Your session expired or changed. Please sign in again.');
        }, identity.demo === true, identity.email_signin === true);
        const [capabilities, projects] = await Promise.all([api.capabilities(), api.projects()]);
        if (attempt !== epoch.current) return;
        setSession({ login: identity.login, api, projects, capabilities });
        if (api.hosted) setSelected(projects.find((item) => item.id === params.get('project')));
        if (installation) {
          window.history.replaceState(null, '', '/');
          const resume = sessionStorage.getItem(setupReturn);
          sessionStorage.removeItem(setupReturn);
          if (resume === 'new') setAdding(true);
          else setSelected(projects.find((item) => item.id === resume));
          if (installation === 'connected')
            setNotice('GitHub App installed. Select the account to continue.');
          else if (installation === 'pending')
            setNotice('Installation pending. Ask your organization administrator to approve it, then refresh access.');
          else setError('Could not verify the installation. Check your GitHub access and try again.');
        }
      } catch (e) {
        if (attempt === epoch.current) setError(message(e));
      } finally {
        if (attempt === epoch.current) setRestoring(false);
      }
    }
    void restore();
    return () => {
      ++epoch.current;
      controller.abort();
    };
  }, []);

  async function logout() {
    if (!session || signingOut) return;
    setSigningOut(true);
    const attempt = epoch.current;
    try {
      await session.api.logout();
      if (attempt === epoch.current) clearSession();
    } catch {
      if (attempt === epoch.current) {
        setError('Unable to confirm sign-out. Check your connection and try again.');
        setSigningOut(false);
      }
    }
  }

  if (restoring) return <main className="wrap"><p role="status">Opening workspace…</p></main>;

  if (!session)
    return (
      <main className="signIn">
        <section className="login">
          <Brand />
          <div className="stack loginPanel">
            <div>
              <h1>Sign in to your workspace</h1>
              <p>{mode === 'email' ? 'We’ll email you a one-time sign-in link.' : 'Use your GitHub account to manage projects and review test runs.'}</p>
            </div>
            {error && <div role="alert">{error}</div>}
            {mode === 'email' ? <EmailSignIn /> : (
              <a className="githubSignIn" href="/api/v1/auth/github/start">
                <GitBranch aria-hidden="true" /> Continue with GitHub <ArrowRight aria-hidden="true" />
              </a>
            )}
          </div>
          <small>
            <ShieldCheck size={16} /> You choose which repositories to connect after sign-in.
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
    if (api.hosted) window.history.replaceState(null, '', '/');
    setSelected(undefined);
    setAdding(false);
    setError('');
    setNotice('');
    api
      .projects()
      .then((items) => setSession((prev) => (prev?.api === api ? { ...prev, projects: items } : prev)))
      .catch((e) => {
        if (sessionEpoch === epoch.current) setError(message(e));
      });
  }

  function connected(item: Project) {
    if (sessionEpoch === epoch.current) {
      if (api.hosted) {
        window.history.replaceState(null, '', '/?' + new URLSearchParams({ project: item.id }));
      }
      setSelected(item);
      setNotice('');
    }
  }

  return (
    <>
      <header>
        <div className="wrap row">
          <Brand />
          {api.demo ? <small>Local workspace · No login</small> : (
            <div className="actions account">
              <small>{api.hosted ? session.login : '@' + session.login}</small>
              <button className="quiet" onClick={logout} disabled={signingOut}>
                <LogOut />
                {signingOut ? 'Signing out…' : 'Sign out'}
              </button>
            </div>
          )}
        </div>
      </header>
      <main className="wrap">
        {(selected || adding) && (
          <button className="quiet back" onClick={home}>
            <ArrowLeft /> All projects
          </button>
        )}
        {error && <div role="alert">{error}</div>}
        {notice && <p className="notice" role="status">{notice}</p>}
        {selected ? (
          <Workspace key={selected.id} api={api} initial={selected} />
        ) : adding ? (
          api.hosted
            ? <HostedConnect api={api} onConnect={connected} />
            : <ConnectForm api={api} capabilities={capabilities} onConnect={connected} />
        ) : (
          <>
            <div className="row pageTitle">
              <div>
                <h1>Projects</h1>
                <p>{api.demo ? 'Run tests against a local copy of the repository.' : 'Manage your repositories, test conventions and runs.'}</p>
              </div>
              {(!api.demo || !projects.length) && <button onClick={() => setAdding(true)}>
                <Plus />
                New project
              </button>}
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
                    onClick={() => connected(project)}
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
                      {!project.github_connected
                        ? 'Reconnect'
                        : project.active_version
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

function EmailSignIn() {
  const [pending, setPending] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [sent, setSent] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const email = String(new FormData(event.currentTarget).get('email')).trim();
    setPending(true);
    setFeedback('');
    setSent(false);
    try {
      await requestEmailLink(email);
      setSent(true);
      setFeedback('If you’re invited, check your inbox and open the link in this browser.');
    } catch (error) {
      setFeedback(message(error));
    } finally {
      setPending(false);
    }
  }

  return (
    <form className="stack" onSubmit={submit}>
      <label>Email address<input name="email" type="email" autoComplete="email" required /></label>
      <button disabled={pending}>{pending ? 'Sending…' : 'Send sign-in link'}</button>
      {feedback && <p role={sent ? 'status' : 'alert'}>{feedback}</p>}
    </form>
  );
}
