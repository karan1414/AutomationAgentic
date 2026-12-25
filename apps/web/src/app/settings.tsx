import { useEffect, useState, type FormEvent } from 'react';
import { ArrowRight, LockKeyhole } from 'lucide-react';
import { GitHubAccess, GitHubError } from './github';
import { message, type Capabilities, type Client, type Credentials, type Project } from '../api';

function readSecrets(form: HTMLFormElement): Credentials {
  const credentials: Credentials = {};
  for (const input of form.querySelectorAll<HTMLInputElement>('[data-secret]')) {
    if (input.value) credentials[input.name as keyof Credentials] = input.value;
    input.value = '';
  }
  return credentials;
}

function Secrets() {
  return (
    <details>
      <summary>Test account and MCP token (optional)</summary>
      <div className="grid">
        <label>
          Test username
          <input name="username" data-secret autoComplete="off" />
        </label>
        <label>
          Test password
          <input name="password" data-secret type="password" autoComplete="new-password" />
        </label>
      </div>
      <label>
        MCP token
        <input name="mcp_token" data-secret type="password" autoComplete="new-password" />
      </label>
    </details>
  );
}

export function ConnectForm({
  api,
  capabilities,
  onConnect,
}: {
  api: Client;
  capabilities: Capabilities;
  onConnect: (project: Project) => void;
}) {
  const [stackIndex, setStack] = useState(0);
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [connected, setConnected] = useState<Project>();
  const stack = capabilities.stacks[stackIndex];
  if (!stack)
    return <div role="alert">No automation profiles are available. Contact your administrator.</div>;

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy || !e.currentTarget.elements.namedItem('base_branch')) return;
    setBusy(true);
    setError('');
    const credentials = readSecrets(e.currentTarget);
    if (!!credentials.username !== !!credentials.password) {
      setBusy(false);
      return setError('Provide both the test username and password, or leave both blank.');
    }
    const fields = new FormData(e.currentTarget);
    const text = (key: string) => String(fields.get(key)).trim();
    try {
      const project = await api.create({
        name: text('name'),
        installation_id: Number(text('installation_id')),
        github_repo_id: Number(text('github_repo_id')),
        staging_url: text('staging_url'),
        base_branch: text('base_branch'),
        credentials,
        provider: stack.provider,
        language: stack.language,
        mcp_config: stack.profiles[Number(text('profile'))],
      });
      // Never repeat project creation if the separate analysis submission fails.
      try {
        await api.submit(project.id, { kind: 'analysis' });
      } catch (err) {
        setError('Project connected. ' + message(err) + ' Open the project to retry analysis.');
        setConnected(project);
        return;
      }
      onConnect(project);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  if (connected)
    return (
      <div className="panel stack">
        <div role="alert">{String(error)}</div>
        <button onClick={() => onConnect(connected)}>
          Open project
          <ArrowRight />
        </button>
      </div>
    );

  return (
    <section className="narrow">
      <h1>New project</h1>
      <p>Connect a repository to discover its testing conventions.</p>
      <form method="post" className="panel stack" onSubmit={submit} autoComplete="off">
        <fieldset disabled={busy} className="stack">
          <GitHubAccess api={api}>
            <hr />
            <label>
              Project name
              <input name="name" required maxLength={100} placeholder="Store QA" />
            </label>
            <label>
              Staging URL
              <input name="staging_url" required type="url" placeholder="https://staging.example.com" />
            </label>
            <hr />
            <h2>Automation</h2>
            <div className="grid">
              <label>
                Provider and language
                <select value={stackIndex} onChange={(e) => setStack(Number(e.target.value))}>
                  {capabilities.stacks.map((s, index) => (
                    <option key={index} value={index}>
                      {s.provider === 'playwright' ? 'Playwright' : s.provider} ·{' '}
                      {s.language === 'typescript' ? 'TypeScript' : s.language}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                MCP profile
                <select key={stackIndex} name="profile">
                  {stack.profiles.map((p, index) => (
                    <option key={index} value={index}>
                      {p.profile} · {p.browser ?? 'chromium'}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <hr />
            <h2>
              <LockKeyhole /> Credentials
            </h2>
            <Secrets />
            {!!error && <GitHubError error={error} />}
            <div className="end">
              <button disabled={busy}>
                {busy ? 'Connecting…' : 'Connect and analyse'}
                <ArrowRight />
              </button>
            </div>
          </GitHubAccess>
        </fieldset>
      </form>
    </section>
  );
}

export function Rotate({ api, id, close }: { api: Client; id: string; close: () => void }) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    try {
      const credentials = readSecrets(event.currentTarget);
      if (!!credentials.username !== !!credentials.password)
        return setError('Provide both the test username and password, or leave both blank.');
      await api.credentials(id, credentials);
      setSaved(true);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  if (saved)
    return (
      <div className="panel row">
        <span role="status">Credentials replaced.</span>
        <button className="quiet" onClick={close}>
          Done
        </button>
      </div>
    );
  return (
    <form method="post" className="panel stack" onSubmit={save} autoComplete="off">
      <div>
        <h2>Replace credentials</h2>
        <p>Enter the full set. Leaving an optional field blank removes its saved value.</p>
      </div>
      <Secrets />
      {error && <div role="alert">{error}</div>}
      <div className="end">
        <button type="button" className="quiet" onClick={close}>
          Cancel
        </button>
        <button disabled={busy}>Replace credentials</button>
      </div>
    </form>
  );
}

export function Reconnect({
  api, project, done,
}: {
  api: Client;
  project: Project;
  done: (current: Project) => void;
}) {
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);

  async function reconnect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const id = Number(new FormData(event.currentTarget).get('installation_id'));
    if (!id) return;
    setBusy(true);
    setError(undefined);
    try {
      done(await api.reconnect(project.id, id));
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel stack" method="post" onSubmit={reconnect}>
      <p>
        Reconnect {project.repository_url.slice(19)} to run tests. Existing rules, run history
        and staging credentials will be preserved.
      </p>
      <fieldset disabled={busy} className="stack">
        <GitHubAccess api={api} projectId={project.id}>
          {!!error && <GitHubError error={error} />}
          <div className="end">
            <button disabled={busy}>{busy ? 'Reconnecting…' : 'Reconnect repository'}</button>
          </div>
        </GitHubAccess>
      </fieldset>
    </form>
  );
}

export function TokenAccess({ api, id, revision, done }: { api: Client; id: string; revision: string; done: () => void }) {
  const [status, setStatus] = useState('Checking access…');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const labels = {
    not_connected: 'Not connected',
    connected: 'Connected',
    reconnect_required: 'Reconnect required',
  };
  useEffect(() => {
    let active = true;
    api.githubTokenStatus(id).then((data) => {
      if (active) setStatus(labels[data.status]);
    }).catch((e) => {
      if (active) { setStatus('Unable to check'); setError(message(e)); }
    });
    return () => { active = false; };
  }, [api, id, revision]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const input = event.currentTarget.elements.namedItem('github_token') as HTMLInputElement;
    const token = input.value.trim();
    input.value = '';
    if (!token) return;
    setBusy(true);
    setError('');
    try {
      await api.saveGitHubToken(id, token);
      setStatus('Connected');
      done();
    } catch (e) { setError(message(e)); }
    finally { setBusy(false); }
  }
  return (
    <form method="post" className="panel stack" autoComplete="off" onSubmit={save}>
      <div className="row">
        <h2>GitHub repository access</h2>
        <span role="status">{status}</span>
      </div>
      <p>Save a token once to use the latest repository code and create draft PRs.
        Give Contents and Pull requests read and write access for this repository.</p>
      <label>
        GitHub token
        <input name="github_token" type="password" autoComplete="new-password" required
          maxLength={4096} placeholder="Enter a new token to connect or replace access" />
      </label>
      <small>Saved securely. Never shown again. Test account credentials are preserved.</small>
      {error && <div role="alert">{error}</div>}
      <div className="end">
        <button disabled={busy}>{busy ? 'Checking access…' : 'Save GitHub access'}</button>
      </div>
    </form>
  );
}
