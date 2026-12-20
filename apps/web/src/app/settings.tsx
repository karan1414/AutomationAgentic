import { useState, type FormEvent } from 'react';
import { ArrowRight, LockKeyhole } from 'lucide-react';
import { message, type Capabilities, type Client, type Credentials, type Project } from '../api';

function readSecrets(form: HTMLFormElement): Credentials {
  const credentials: Credentials = { github_token: '' };
  for (const input of form.querySelectorAll<HTMLInputElement>('[data-secret]')) {
    if (input.value) credentials[input.name as keyof Credentials] = input.value;
    input.value = '';
  }
  return credentials;
}

function Secrets() {
  return (
    <>
      <label>
        GitHub token
        <input
          name="github_token"
          data-secret
          type="password"
          required
          autoComplete="new-password"
          placeholder="Repository-scoped access token"
        />
      </label>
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
    </>
  );
}

export function ConnectForm({
  api,
  capabilities,
  onConnect,
  cancel,
}: {
  api: Client;
  capabilities: Capabilities;
  onConnect: (project: Project) => void;
  cancel: () => void;
}) {
  const [stackIndex, setStack] = useState(0);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [connected, setConnected] = useState<Project>();
  const stack = capabilities.stacks[stackIndex];
  if (!stack)
    return <div role="alert">No automation profiles are available. Contact your administrator.</div>;

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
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
        repository_url: text('repository_url'),
        staging_url: text('staging_url'),
        base_branch: text('base_branch') || undefined,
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
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  if (connected)
    return (
      <div className="panel stack">
        <div role="alert">{error}</div>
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
        <h2>Repository</h2>
        <div className="grid">
          <label>
            Project name
            <input name="name" required maxLength={100} placeholder="Store QA" />
          </label>
          <label>
            Base branch
            <input name="base_branch" placeholder="Repository default" />
          </label>
        </div>
        <label>
          GitHub repository URL
          <input name="repository_url" required type="url" placeholder="https://github.com/owner/repo" />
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
        {error && <div role="alert">{error}</div>}
        <div className="end">
          <button type="button" className="quiet" disabled={busy} onClick={cancel}>
            Cancel
          </button>
          <button disabled={busy}>
            {busy ? 'Connecting…' : 'Connect and analyse'}
            <ArrowRight />
          </button>
        </div>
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
