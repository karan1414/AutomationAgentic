import { useEffect, useState, type FormEvent } from 'react';
import { FileUp, Play } from 'lucide-react';
import { message, type Batch, type BatchRequest, type Client } from '../api';
import { ReviewDialog } from './batch-review';

type BatchFiles = BatchRequest['files'];

const statusLabel = {
  queued: 'Queued',
  running: 'Running',
  blocked: 'Blocked',
  ready_for_review: 'Ready for review',
  pending: 'Pending',
  passed: 'Passed',
  reproducible_failure: 'Reproducible assertion failure',
  not_verified: 'Not verified',
};

const stageLabel = {
  pending: 'Waiting for a worker',
  checkout: 'Checking out the repository',
  retrieve: 'Finding reusable code',
  inspect: 'Checking staging',
  generate: 'Generating tests',
  verify: 'Verifying tests',
};

function pending(batch: Batch) {
  return batch.status === 'running' || batch.status === 'queued' ||
    batch.publication?.status === 'queued' || batch.publication?.status === 'running';
}

export function BatchWorkspace({ api, projectId, version }: {
  api: Client;
  projectId: string;
  version: number;
}) {
  const [batches, setBatches] = useState<Batch[]>([]);
  const [historyError, setHistoryError] = useState('');
  const [historyReload, setHistoryReload] = useState(0);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [files, setFiles] = useState<BatchFiles>([]);
  const [staging, setStaging] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [reviewing, setReviewing] = useState<string>();
  const reviewedBatch = batches.find((batch) => batch.id === reviewing);

  useEffect(() => {
    let cancelled = false;
    api.batches(projectId).then((items) => {
      if (!cancelled) {
        setBatches(items);
        setHistoryError('');
      }
    }).catch((e) => {
      if (!cancelled) setHistoryError(message(e));
    }).finally(() => {
      if (!cancelled) setHistoryLoading(false);
    });
    return () => { cancelled = true; };
  }, [api, projectId, historyReload]);

  const pendingIds = batches.filter(pending)
    .map((b) => b.id).join(',');
  useEffect(() => {
    if (!pendingIds) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const updates = await Promise.all(pendingIds.split(',').map((id) => api.batch(projectId, id)));
        if (!cancelled) {
          setBatches((items) => items.map((item) => updates.find((b) => b.id === item.id) ?? item));
          setHistoryError('');
        }
      } catch (e) {
        if (!cancelled) setHistoryError(message(e));
      }
      if (!cancelled) timer = setTimeout(poll, 2500);
    }
    timer = setTimeout(poll, 1200);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [api, projectId, pendingIds]);

  async function load(selection: File[]) {
    setError('');
    if (!selection.length) return;
    setFiles([]);
    setBusy(true);
    try {
      const names = selection.map((file) => file.name.toLowerCase());
      if (selection.length > 5 || new Set(names).size !== names.length ||
          selection.some((file) => file.name.length > 128 ||
            !/^[a-z0-9_][a-z0-9_. -]*\.(feature|txt)$/i.test(file.name)) ||
          selection.reduce((total, file) => total + file.size, 0) > 200000) {
        setError('Choose up to five uniquely named .feature or .txt files, at most 200 KB total.');
        return;
      }
      const decoder = new TextDecoder('utf-8', { fatal: true });
      const contents = await Promise.all(selection.map(async (file) => ({
        name: file.name, text: decoder.decode(await file.arrayBuffer()),
      })));
      if (contents.some((file) => !file.text.trim() || file.text.length > 100000 || file.text.includes('\0'))) {
        setError('Each file must contain non-empty UTF-8 text of at most 100,000 characters.');
        return;
      }
      setFiles(contents);
    } catch {
      setError('The selected files must be UTF-8 text.');
    } finally {
      setBusy(false);
    }
  }

  async function verify(event: FormEvent) {
    event.preventDefault();
    if (busy || !files.length) return;
    if (Boolean(username.trim()) !== Boolean(password.trim())) {
      setError('Enter both test account fields, or leave both blank.');
      return;
    }
    setError('');
    setBusy(true);
    const credentials = username.trim() && password.trim() ? { username, password } : undefined;
    try {
      const batch = await api.submitBatch(projectId, {
        framework_version: version, staging_url: staging.trim(), files,
        ...(credentials ? { credentials } : {}),
      });
      setBatches((items) => [batch, ...items.filter((item) => item.id !== batch.id)]);
      setFiles([]);
    } catch (e) {
      setError(message(e));
    } finally {
      setUsername('');
      setPassword('');
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <form className="panel stack" onSubmit={verify}>
        <div>
          <h2><FileUp /> Upload and verify</h2>
          <p>Upload up to five Gherkin (.feature) or plain-text (.txt) files. If any file cannot be verified, the whole batch is blocked.</p>
          <p>In a .txt file, put each expected result on its own <code>Expected:</code> line after the steps.</p>
        </div>
        <label>
          Test files
          <input type="file" accept=".feature,.txt" multiple disabled={busy} onChange={(event) => {
            const selected = Array.from(event.currentTarget.files ?? []);
            event.currentTarget.value = '';
            void load(selected);
          }} />
        </label>
        {!!files.length && <ul className="batchFiles">
          {files.map((file) => (
            <li key={file.name} className="row">
              <span>{file.name}</span>
              <button type="button" className="quiet" disabled={busy}
                aria-label={'Remove ' + file.name}
                onClick={() => setFiles((items) => items.filter((item) => item !== file))}>
                Remove
              </button>
            </li>
          ))}
        </ul>}
        <label>
          Approved staging URL
          <input type="url" required disabled={busy} value={staging} onChange={(event) => setStaging(event.target.value)}
            maxLength={2048} placeholder="https://staging.example.org/" />
        </label>
        <div className="grid">
          <label>
            Test username (optional)
            <input autoComplete="off" disabled={busy} maxLength={256} value={username} onChange={(event) => setUsername(event.target.value)} />
          </label>
          <label>
            Test password (optional)
            <input type="password" autoComplete="new-password" disabled={busy} maxLength={1024} value={password}
              onChange={(event) => setPassword(event.target.value)} />
          </label>
        </div>
        {error && <p role="alert">{error}</p>}
        <div className="row">
          <small>Using approved rules v{version}</small>
          <button disabled={busy || historyLoading || !files.length}><Play /> Verify batch</button>
        </div>
      </form>
      <section className="panel history">
        <h2>Batch history</h2>
        {historyError && <p role="alert">{historyError}{' '}
          <button className="quiet" disabled={busy || historyLoading} onClick={() => {
            setHistoryLoading(true);
            setHistoryReload((value) => value + 1);
          }}>Reload batches</button>
        </p>}
        {!batches.length && !historyError && <p>Verification results will appear here.</p>}
        <div aria-live="polite">
          {batches.map((batch) => <BatchResult key={batch.id} batch={batch} review={() => setReviewing(batch.id)} />)}
        </div>
      </section>
      {reviewedBatch && <ReviewDialog key={reviewedBatch.id} api={api} batch={reviewedBatch}
        onClose={() => setReviewing(undefined)}
        onUpdate={(updated) => setBatches((items) => items.map((item) => item.id === updated.id ? updated : item))}
      />}
    </div>
  );
}

function BatchResult({ batch, review }: { batch: Batch; review: () => void }) {
  return (
    <article className="run">
      <div className="row">
        <strong>{statusLabel[batch.status]}</strong>
        <small>{new Date(batch.created_at).toLocaleString()}</small>
      </div>
      <p className="meta">
        Rules v{batch.framework_version}
        {batch.base_sha && ' · Commit ' + batch.base_sha.slice(0, 7)}
        {(batch.status === 'queued' || batch.status === 'running') && ' · ' + stageLabel[batch.stage]}
      </p>
      {batch.summary && <p>{batch.summary}</p>}
      {batch.status === 'ready_for_review' && batch.test_result === 'failed' && (
        <p>Verified with a reproducible assertion failure; this batch did not pass.</p>
      )}
      <ul className="batchFiles">
        {batch.results.map((file) => (
          <li key={file.name}>
            <strong>{file.name}</strong>{' · '}{statusLabel[file.status]}
            {file.summary && <p className="fileSummary">{file.summary}</p>}
            {file.mapping && <details>
              <summary>Test coverage</summary>
              <ul>{Object.entries(file.mapping).map(([outcome, title]) => <li key={outcome}>{outcome} → {title}</li>)}</ul>
            </details>}
          </li>
        ))}
      </ul>
      {batch.publication?.status === 'queued' || batch.publication?.status === 'running'
        ? <p role="status">Creating draft PR…</p>
        : batch.publication?.summary && <p>{batch.publication.summary}</p>}
      {batch.status === 'ready_for_review' && (
        <div className="actions">
          <button className="quiet" onClick={review}>Review changes</button>
          {batch.publication?.pr_url?.startsWith('https://github.com/') && (
            <a href={batch.publication.pr_url} target="_blank" rel="noopener noreferrer">Open draft PR</a>
          )}
        </div>
      )}
    </article>
  );
}
