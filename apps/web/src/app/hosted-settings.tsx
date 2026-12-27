import { useEffect, useState, type FormEvent } from 'react';
import { message, type Client, type ModelConnection, type ModelSettings, type Project } from '../api';

function text(fields: FormData, name: string) {
  return String(fields.get(name) ?? '').trim();
}

function aiConnection(fields: FormData): ModelConnection {
  const provider = fields.get('provider') === 'azure_openai' ? 'azure_openai' : 'openai';
  return {
    provider, model: text(fields, 'model'), api_key: text(fields, 'api_key'),
    ...(provider === 'azure_openai' ? { endpoint: text(fields, 'endpoint') } : {}),
  };
}

function AiFields({ settings }: { settings?: ModelSettings }) {
  const [provider, setProvider] = useState(settings?.provider ?? 'openai');
  return (
    <div className="stack">
      <label>
        AI provider
        <select name="provider" value={provider}
          onChange={(e) => setProvider(e.target.value === 'azure_openai' ? 'azure_openai' : 'openai')}>
          <option value="openai">OpenAI</option>
          <option value="azure_openai">Azure OpenAI</option>
        </select>
      </label>
      <div className="stack" key={provider}>
        {provider === 'azure_openai' && (
          <label>
            Azure resource endpoint
            <input name="endpoint" type="url" required
              placeholder="https://your-resource.openai.azure.com" defaultValue={settings?.endpoint} />
          </label>
        )}
        <label>
          {provider === 'azure_openai' ? 'Deployment name' : 'Model'}
          <input name="model" required maxLength={128}
            defaultValue={settings?.provider === provider ? settings.model : undefined} />
        </label>
        <label>AI API key<input name="api_key" type="password" autoComplete="new-password"
          required maxLength={4096} /></label>
      </div>
    </div>
  );
}

export function HostedConnect({ api, onConnect }: { api: Client; onConnect: (project: Project) => void }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [verified, setVerified] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = event.currentTarget;
    const test = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'test';
    const fields = new FormData(form);
    const ai = aiConnection(fields);
    setPending(true);
    setError('');
    setVerified(false);
    try {
      if (test) {
        for (const name of ['api_key', 'model', 'endpoint']) {
          const input = form.elements.namedItem(name) as HTMLInputElement | null;
          if (input && !input.reportValidity()) return;
        }
        await api.testModel(ai);
        setVerified(true);
        return;
      }
      const branch = text(fields, 'base_branch');
      const project = await api.createHosted({
        name: text(fields, 'name'), repository_url: text(fields, 'repository_url'),
        github_token: text(fields, 'github_token'), ai, ...(branch ? { base_branch: branch } : {}),
      });
      form.reset();
      onConnect(project);
    } catch (err) {
      setError(message(err));
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="narrow">
      <h1>Connect repository</h1>
      <form className="panel stack" method="post" autoComplete="off"
        onChange={() => setVerified(false)} onSubmit={submit}>
        <fieldset className="stack" disabled={pending}>
          <label>Project name<input name="name" required maxLength={100} /></label>
          <label>GitHub repository URL<input name="repository_url" type="url" required
            placeholder="https://github.com/owner/repo" /></label>
          <label>Base branch<input name="base_branch" placeholder="Repository default" /></label>
          <label>GitHub token<input name="github_token" type="password" autoComplete="new-password"
            required maxLength={4096} /></label>
          <small>Use a fine-grained token for this repository with Contents and Pull requests read/write.</small>
          <hr />
          <AiFields />
          <div className="actions">
            <button>Connect project</button>
            <button type="submit" value="test" formNoValidate className="outline">Test AI connection</button>
          </div>
          {pending && <p role="status">Checking connection…</p>}
          {verified && <p role="status">AI connection verified.</p>}
          {error && <div role="alert">{error}</div>}
        </fieldset>
      </form>
    </section>
  );
}

export function ProjectAiSettings({ api, projectId }: { api: Client; projectId: string }) {
  const [settings, setSettings] = useState<ModelSettings>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    let active = true;
    api.modelSettings(projectId).then(
      (data) => { if (active) setSettings(data); },
      (err) => { if (active) setError(message(err)); },
    );
    return () => { active = false; };
  }, [api, projectId]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = event.currentTarget;
    const ai = aiConnection(new FormData(form));
    setPending(true);
    setError('');
    setSaved(false);
    try {
      await api.saveModel(projectId, ai);
      form.reset();
      const { api_key: _key, ...publicSettings } = ai;
      setSettings({ ...publicSettings, configured: true });
      setSaved(true);
    } catch (err) {
      setError(message(err));
    } finally {
      setPending(false);
    }
  }

  return (
    <form className="panel stack" method="post" autoComplete="off" onSubmit={save}>
      <h2>AI connection</h2>
      {settings ? (
        <fieldset className="stack" disabled={pending}>
          {settings.configured && <p>Connected · {settings.provider === 'azure_openai' ? 'Azure OpenAI' : 'OpenAI'} · {settings.model}</p>}
          <AiFields key={JSON.stringify(settings)} settings={settings} />
          <button>{pending ? 'Verifying…' : 'Verify and replace AI credentials'}</button>
        </fieldset>
      ) : !error && <p role="status">Loading AI settings…</p>}
      {saved && <p role="status">AI settings saved.</p>}
      {error && <div role="alert">{error}</div>}
    </form>
  );
}
