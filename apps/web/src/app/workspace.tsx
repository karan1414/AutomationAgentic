import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  ArrowUpRight,
  Check,
  FileUp,
  GitBranch,
  GitPullRequest,
  History,
  KeyRound,
  Play,
  RefreshCw,
} from 'lucide-react';
import { ApiError, message, running, type Client, type Framework, type Job, type Project } from '../api';
import { Reconnect, Rotate, TokenAccess } from './settings';
import { ProjectAiSettings } from './hosted-settings';
import { BatchWorkspace } from './batch-workspace';

type Props = { api: Client; initial: Project };

export function Workspace({ api, initial }: Props) {
  const [project, setProject] = useState(initial);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [draft, setDraft] = useState<Framework>();
  const [active, setActive] = useState<Framework>();
  const [error, setError] = useState('');
  const [editing, setEditing] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const revision = useRef(0);
  const id = project.id;
  const analysing = jobs.some((j) => j.kind === 'analysis' && running(j));

  const refresh = useCallback(async () => {
    const seq = ++revision.current;
    try {
      const history = await api.jobs(id);
      const current = await api.project(id);
      const [latest, approved] = await Promise.all([
        current.latest_version && current.latest_version !== current.active_version
          ? api.framework(id, current.latest_version)
          : undefined,
        current.active_version ? api.framework(id, current.active_version) : undefined,
      ]);
      if (revision.current !== seq) return;
      setProject(current);
      setActive(approved);
      setDraft(latest);
      setJobs(history);
      setLoaded(true);
      setError('');
    } catch (e) {
      if (revision.current === seq) setError(message(e));
    }
  }, [api, id]);

  useEffect(() => {
    void refresh();
    return () => {
      ++revision.current;
    };
  }, [refresh]);

  const pendingIds = jobs
    .filter(running)
    .map((job) => job.id)
    .join(',');
  useEffect(() => {
    if (!pendingIds) return;
    const pending = pendingIds.split(',');
    let stop = false;
    let delay = 1200;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      const seq = revision.current;
      try {
        const updates = await Promise.all(pending.map((jobId) => api.job(id, jobId)));
        if (stop) return;
        if (seq !== revision.current) {
          timer = setTimeout(poll, delay);
          return;
        }
        if (updates.some((j) => j.kind === 'analysis' && !running(j))) {
          await refresh();
        } else {
          setJobs((prev) => prev.map((j) => updates.find((u) => u.id === j.id) ?? j));
          setError('');
        }
      } catch (e) {
        if (!stop) setError(message(e));
      }
      if (!stop) {
        delay = Math.min(10000, delay * 1.6);
        timer = setTimeout(poll, delay);
      }
    }
    timer = setTimeout(poll, delay);
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [api, id, pendingIds, refresh]);

  async function analyse() {
    if (busy || analysing) return;
    setBusy(true);
    try {
      await api.submit(id, { kind: 'analysis' });
      await refresh();
    } catch (e) {
      await refresh();
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack workspace">
      <div className="row">
        <div>
          <h1>{project.name}</h1>
          <p className="repo">
            <GitBranch />
            {project.repository_url.slice(19)} · {project.base_branch}
          </p>
        </div>
        <div className="actions">
          {(api.hosted || (!api.demo && project.github_connected)) && (
            <button className="outline" onClick={() => setReconnecting(!reconnecting)}>
              <GitBranch /> {reconnecting ? 'Close GitHub access' : 'GitHub access'}
            </button>
          )}
          <button className="outline" onClick={() => setEditing(!editing)}>
            <KeyRound />
            {api.hosted ? 'AI settings' : 'Credentials'}
          </button>
          <button className="outline" disabled={!loaded || !project.github_connected || busy || analysing} onClick={analyse}>
            <RefreshCw />
            {analysing ? 'Analysing…' : api.hosted && (draft || active) ? 'Reanalyse repository' : 'Analyse repository'}
          </button>
        </div>
      </div>
      {!api.hosted && (reconnecting || !project.github_connected) && (
        <Reconnect api={api} project={project} done={(current) => {
          setProject(current);
          setReconnecting(false);
          void refresh();
        }} />
      )}
      {(api.demo || api.hosted && reconnecting) && <TokenAccess api={api} id={id} revision={jobs.filter(j => !running(j)).map(j => j.id).join(",")} done={() => { void refresh(); }} />}
      {editing && (api.hosted
        ? <ProjectAiSettings api={api} projectId={id} />
        : <Rotate api={api} id={id} close={() => setEditing(false)} />)}
      {error && (
        <div role="alert">
          {error}{' '}
          <button className="quiet" onClick={refresh}>
            Reload
          </button>
        </div>
      )}
      {!loaded && !error && <p role="status">Loading project…</p>}
      {loaded && (
        <>
          {!draft && !active && (
            <section className="panel">
              <h2>{analysing ? 'Analysing your repository' : 'No framework yet'}</h2>
              <p>
                {analysing
                  ? 'This page updates automatically when your rules are ready to review.'
                  : 'Run repository analysis and approve its rules before generating tests.'}
              </p>
            </section>
          )}
          {draft && (
            <Approval key={draft.version} draft={draft} api={api} refresh={refresh} stale={setError} />
          )}
          {active && (
            <section className="workGrid">
              {api.hosted ? (
                <BatchWorkspace api={api} projectId={id} version={active.version} />
              ) : project.github_connected ? (
                <Composer api={api} id={id} refresh={refresh} version={active.version} />
              ) : (
                <p>Reconnect your GitHub repository to generate a test.</p>
              )}
              <aside className="panel">
                <h2>
                  <Check /> Active rules v{active.version}
                </h2>
                <p>Playwright · TypeScript</p>
                <p className="meta">
                  {project.mcp_config.profile} · {project.mcp_config.browser ?? 'chromium'}
                </p>
                <pre>{active.approved_rules}</pre>
                {api.hosted && <Findings framework={active} />}
                <details>
                  <summary>Original proposal</summary>
                  <pre>{active.proposed_rules}</pre>
                </details>
              </aside>
            </section>
          )}
          <section className="panel history">
            <div className="row">
              <h2>
                <History /> Run history
              </h2>
              <button className="quiet" onClick={refresh}>
                <RefreshCw />
                Refresh
              </button>
            </div>
            {!jobs.length && <p>Your analysis and test runs will appear here.</p>}
            <div aria-live="polite">
              {jobs.map((job) => (
                  <Run
                    key={job.id}
                    job={job}
                    demo={api.demo}
                    pastProposal={job.kind === 'analysis' && job.framework_version !== draft?.version &&
                      job.framework_version !== active?.version && job.framework_version
                      ? <PastProposal api={api} projectId={id} version={job.framework_version} />
                      : undefined}
                  />
              ))}
            </div>
          </section>
        </>
      )}
    </div>
  );
}

function Findings({ framework }: { framework: Framework }) {
  const { findings, source_sha: sha } = framework;
  return (
    <section className="stack analysisFindings" aria-label="Repository findings">
      <div>
        <h3>Repository findings</h3>
        <small>Analyzed commit <code title={sha}>{sha.slice(0, 7)}</code></small>
      </div>
      {findings ? (
        <>
          <p><strong>Framework:</strong> {findings.framework}</p>
          <FindingList title="Test folders" items={findings.test_folders} />
          <FindingList title="Reusable helpers" items={findings.reusable_helpers} />
          <FindingList title="Conflicts and gaps" items={findings.conflicts} />
          <details>
            <summary>Scan coverage</summary>
            <p>{findings.scan_coverage}</p>
          </details>
        </>
      ) : (
        <p>This version predates structured findings. Reanalyse to see them in a new proposal.</p>
      )}
    </section>
  );
}

function FindingList({ title, items }: { title: string; items: string[] }) {
  return (
    <div>
      <h4>{title}</h4>
      {items.length ? <ul>{items.map((item, i) => <li key={i}>{item}</li>)}</ul> : <p>None found in the scan.</p>}
    </div>
  );
}

function PastProposal({ api, projectId, version }: { api: Client; projectId: string; version: number }) {
  const [framework, setFramework] = useState<Framework>();
  const [error, setError] = useState('');
  return (
    <details onToggle={async (event) => {
      if (!event.currentTarget.open || framework) return;
      setError('');
      try {
        setFramework(await api.framework(projectId, version));
      } catch (e) {
        setError(message(e));
      }
    }}>
      <summary>View rules v{version}</summary>
      {framework ? (
        <div className="stack">
          <Findings framework={framework} />
          <div><h4>Original proposal</h4><pre>{framework.proposed_rules}</pre></div>
          {framework.approved && <div><h4>Approved rules</h4><pre>{framework.approved_rules}</pre></div>}
        </div>
      ) : error ? <p role="alert">{error}</p> : <p role="status">Loading proposal…</p>}
    </details>
  );
}

function Approval({
  draft,
  api,
  refresh,
  stale,
}: {
  draft: Framework;
  api: Client;
  refresh: () => Promise<void>;
  stale: (s: string) => void;
}) {
  const [rules, setRules] = useState(draft.proposed_rules);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function approve() {
    if (busy) return;
    setBusy(true);
    try {
      await api.approve(draft.project_id, draft.version, rules);
      await refresh();
    } catch (e) {
      if (e instanceof ApiError && e.code === 'stale_version') {
        await refresh();
        stale('The framework changed. Review the latest version before approving.');
      } else setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel stack">
      <div>
        <h2>Review proposed rules v{draft.version}</h2>
        <p>Edit the conventions below. Approval applies only to future tests.</p>
      </div>
      <div className="workGrid">
        <Findings framework={draft} />
        <div className="stack">
          <label>
            Framework rules
            <textarea rows={10} value={rules} maxLength={50000} onChange={(e) => setRules(e.target.value)} />
          </label>
          <details>
            <summary>Original proposal</summary>
            <pre>{draft.proposed_rules}</pre>
          </details>
        </div>
      </div>
      {error && <div role="alert">{error}</div>}
      <div className="end">
        <button disabled={busy || !rules.trim()} onClick={approve}>
          <Check />
          {api.hosted ? 'Approve and continue' : 'Approve rules'}
        </button>
      </div>
    </section>
  );
}

function Composer({
  api,
  id,
  version,
  refresh,
}: {
  api: Client;
  id: string;
  version: number;
  refresh: () => Promise<void>;
}) {
  const [type, setType] = useState<'feature' | 'test_case'>('test_case');
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const file = useRef<HTMLInputElement>(null);

  async function load(input: File) {
    setBusy(true);
    try {
      if (input.size > 400000) throw new Error();
      const content = new TextDecoder('utf-8', { fatal: true }).decode(await input.arrayBuffer());
      if (content.length > 100000) throw new Error();
      setText(content);
      setType('feature');
      setError('');
    } catch {
      setError('Choose a UTF-8 feature file of at most 100,000 characters.');
    } finally {
      setBusy(false);
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy || !text.trim()) return;
    setBusy(true);
    try {
      await api.submit(id, { kind: 'generation', input_type: type, input_text: text });
      setText('');
      setError('');
      await refresh();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="panel stack" onSubmit={submit}>
      <div>
        <h2>Generate a test</h2>
        <p>Describe the steps and expected result. Leave out credentials.</p>
      </div>
      <div className="row">
        <select
          aria-label="Input type"
          value={type}
          onChange={(e) => setType(e.target.value === 'feature' ? 'feature' : 'test_case')}
        >
          <option value="test_case">Test case</option>
          <option value="feature">Gherkin feature</option>
        </select>
        <input
          type="file"
          hidden
          ref={file}
          accept=".feature,.txt"
          onChange={(e) => {
            const input = e.target.files?.[0];
            if (input) void load(input);
            e.target.value = '';
          }}
        />
        <button type="button" className="quiet" disabled={busy} onClick={() => file.current?.click()}>
          <FileUp />
          Load feature
        </button>
      </div>
      <textarea
        aria-label="Scenario"
        value={text}
        maxLength={100000}
        rows={7}
        placeholder={
          type === 'feature'
            ? 'Feature: Sign in\n  Scenario: Valid account\n    Given …'
            : 'Sign in with the test account. Verify that the Dashboard heading appears.'
        }
        onChange={(e) => setText(e.target.value)}
        disabled={busy}
      />
      {error && <div role="alert">{error}</div>}
      <div className="row">
        <small>Using rules v{version}</small>
        <button disabled={!text.trim() || busy}>
          <Play />
          Generate test
        </button>
      </div>
    </form>
  );
}

function Run({ job, demo, pastProposal }: { job: Job; demo: boolean; pastProposal?: React.ReactNode }) {
  const preview = demo && job.status === 'blocked' && job.stage === 'publish' && job.test_result && job.error_code === 'needs_input';
  const status = preview ? 'Local result' : {
    queued: 'Queued',
    running: 'Running',
    blocked: 'Action needed',
    failed: 'Failed',
    succeeded: 'Succeeded',
    draft_pr: 'Draft PR',
  }[job.status];
  return (
    <article className="run">
      <div className="row">
        <div className="actions">
          <strong>{job.kind === 'analysis' ? 'Repository analysis' : 'Test generation'}</strong>
          <span className={'badge ' + job.status}>{status}</span>
        </div>
        <small>{new Date(job.created_at).toLocaleString()}</small>
      </div>
      <p className="meta">
        Stage: {preview ? 'Complete' : { generate: 'Generating', verify: 'Verifying', publish: 'Creating draft PR' }[job.stage as string] ?? job.stage} · Attempt {job.attempts}
        {job.framework_version ? ' · Rules v' + job.framework_version : ''}
        {job.kind === 'generation' && ' · Repairs ' + job.repairs + '/2'}
        {job.test_result && ' · Tests ' + job.test_result}
      </p>
      {job.summary && <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{job.summary}</p>}
      {pastProposal}
      {!preview && job.status === 'blocked' && <p>{demo && job.error_code === 'access_denied'
        ? 'Check or update GitHub access above, then submit a new request.'
        : 'Resolve this issue and submit a new request.'}</p>}
      {job.pr_url?.startsWith('https://github.com/') && (
        <a href={job.pr_url} rel="noopener noreferrer" target="_blank">
          <GitPullRequest />
          Review draft PR
          <ArrowUpRight />
        </a>
      )}
    </article>
  );
}
