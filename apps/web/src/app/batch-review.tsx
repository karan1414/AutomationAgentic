import { useEffect, useMemo, useRef, useState } from 'react';
import { FileCode2, GitPullRequest, X } from 'lucide-react';
import { message, type Batch, type BatchReview, type Client, type DiffFile } from '../api';

const PAGE_SIZE = 200;

export function ReviewDialog({ api, batch, onClose, onUpdate }: {
  api: Client;
  batch: Batch;
  onClose: () => void;
  onUpdate: (batch: Batch) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [review, setReview] = useState<BatchReview>();
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  const [selected, setSelected] = useState('');
  const [loadError, setLoadError] = useState('');
  const [publishError, setPublishError] = useState('');
  const [current, setCurrent] = useState('');
  const [baseError, setBaseError] = useState('');
  const [busy, setBusy] = useState(false);
  const publication = batch.publication;
  const published = publication?.status === 'published';
  const publishing = publication?.status === 'queued' || publication?.status === 'running';
  const stale = publication?.error_code === 'stale_base' || Boolean(review && current && current !== review.base_sha);

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  useEffect(() => {
    let cancelled = false;
    api.batchReview(batch.project_id, batch.id).then((result) => {
      if (!cancelled) {
        setReview(result);
        setCurrent(result.current_base_sha);
        setSelected(result.files[0]?.path ?? '');
      }
    }).catch((error) => {
      if (!cancelled) setLoadError(message(error));
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => { cancelled = true; };
  }, [api, batch.project_id, batch.id, reload]);

  useEffect(() => {
    if (!published) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function check() {
      try {
        const status = await api.batchBaseStatus(batch.project_id, batch.id);
        if (!cancelled) {
          setCurrent(status.current_base_sha);
          setBaseError('');
        }
      } catch {
        if (!cancelled) setBaseError('Could not check whether the base branch has moved.');
      }
      if (!cancelled) timer = setTimeout(check, 30000);
    }
    void check();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [api, batch.project_id, batch.id, published]);

  async function publish() {
    if (!review || stale || busy || publishing || published || batch.reverify_required) return;
    setBusy(true);
    setPublishError('');
    try {
      onUpdate(await api.publishBatch(batch.project_id, batch.id, review.digest,
        publication?.status === 'failed' ? publication.id : undefined));
    } catch (error) {
      setPublishError(message(error));
    } finally {
      setBusy(false);
    }
  }

  const file = review?.files.find((item) => item.path === selected);
  return (
    <dialog className="reviewDialog" ref={dialog} onClose={onClose} aria-labelledby="review-title">
      <header className="row reviewHeader">
        <div>
          <h2 id="review-title">Review changes</h2>
          <p className="meta">Rules v{batch.framework_version} · Base {batch.base_sha?.slice(0, 7)}</p>
        </div>
        <div className="actions">
          {publication?.pr_url?.startsWith('https://github.com/') && (
            <a href={publication.pr_url} rel="noopener noreferrer" target="_blank">Open draft PR</a>
          )}
          {review && !published && (
            <button disabled={stale || busy || publishing || batch.reverify_required} onClick={publish}>
              <GitPullRequest />
              {busy || publishing ? 'Creating draft PR…' : publication?.status === 'failed' ? 'Retry draft PR' : 'Create draft PR'}
            </button>
          )}
          <button className="quiet" aria-label="Close review" onClick={() => dialog.current?.close()}><X /></button>
        </div>
      </header>
      {batch.reverify_required && !published && <p role="alert" className="reviewNotice">
        This batch predates the current assertion checks. Upload and verify a new batch before publishing.
      </p>}
      {stale && <p role="alert" className="reviewNotice">
        The base branch moved. {published
          ? 'Verify against the new base before marking this draft ready on GitHub.'
          : 'Upload and verify a new batch before creating a draft PR.'}
      </p>}
      {baseError && <p role="status" className="reviewNotice">{baseError}</p>}
      {publication?.status === 'failed' && !stale && <p role="alert" className="reviewNotice">{publication.summary}</p>}
      {publishError && <p role="alert" className="reviewNotice">{publishError}</p>}
      {loading && <p role="status" className="reviewNotice">Loading verified changes…</p>}
      {loadError && <p role="alert" className="reviewNotice">
        {loadError}{' '}
        <button className="quiet" onClick={() => {
          setLoading(true);
          setLoadError('');
          setReload((value) => value + 1);
        }}>Reload review</button>
      </p>}
      {review && <div className="reviewLayout">
        <aside className="reviewSidebar">
          <nav aria-label="Changed files">
            <h3>Changed files</h3>
            <FileTree files={review.files} selected={selected} select={setSelected} />
          </nav>
          <section>
            <h3>Verification</h3>
            <p>{review.summary}</p>
            <ul className="batchFiles">
              {review.results.map((item) => <li key={item.name}>
                {item.name} · {item.status === 'passed' ? 'Passed' : 'Reproducible assertion failure'}
                {item.mapping && <details><summary>Test coverage</summary>
                  <ul>{Object.entries(item.mapping).map(([outcome, title]) => (
                    <li key={outcome}>{outcome} → {title}</li>
                  ))}</ul>
                </details>}
              </li>)}
            </ul>
          </section>
        </aside>
        {file && <Diff key={file.path} file={file} />}
      </div>}
    </dialog>
  );
}

function FileTree({ files, selected, select, prefix = '' }: {
  files: DiffFile[]; selected: string; select: (path: string) => void; prefix?: string;
}) {
  const folders = new Map<string, DiffFile[]>();
  const here: DiffFile[] = [];
  for (const file of files) {
    const relative = file.path.slice(prefix.length);
    const slash = relative.indexOf('/');
    if (slash === -1) {
      here.push(file);
    } else {
      const folder = relative.slice(0, slash);
      const entries = folders.get(folder) ?? [];
      entries.push(file);
      folders.set(folder, entries);
    }
  }
  return (
    <ul className="reviewFiles">
      {[...folders].map(([folder, children]) => (
        <li key={folder}><details open>
          <summary>{folder}</summary>
          <FileTree files={children} selected={selected} select={select} prefix={prefix + folder + '/'} />
        </details></li>
      ))}
      {here.map((item) => (
        <li key={item.path}>
          <button className="quiet" title={item.path} aria-current={selected === item.path ? 'true' : undefined}
            onClick={() => select(item.path)}>
            <FileCode2 /> <span>{item.path.slice(prefix.length)}</span>
            <span aria-label={item.added ? 'Added' : 'Modified'}>{item.added ? 'A' : 'M'}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function Diff({ file }: { file: DiffFile }) {
  const [page, setPage] = useState(0);
  const left = useMemo(() => file.before.match(/[^\n]*\n|[^\n]+$/g) ?? [], [file.before]);
  const right = useMemo(() => file.after.match(/[^\n]*\n|[^\n]+$/g) ?? [], [file.after]);
  const pageStart = page * PAGE_SIZE;
  let total = 0;
  const rows = file.edits.flatMap((edit) => {
    const start = total;
    const beforeCount = edit.before_end - edit.before_start;
    const afterCount = edit.after_end - edit.after_start;
    total += Math.max(beforeCount, afterCount);
    const first = Math.max(0, pageStart - start);
    const end = Math.min(total - start, pageStart + PAGE_SIZE - start);
    return Array.from({ length: Math.max(0, end - first) }, (_, index) => {
      const offset = first + index;
      const before = offset < beforeCount ? edit.before_start + offset : undefined;
      const after = offset < afterCount ? edit.after_start + offset : undefined;
      return (
        <tr key={start + offset}>
          <Line index={before} text={before === undefined ? '' : left[before]} tone={edit.kind === 'equal' ? '' : 'removed'} />
          <Line index={after} text={after === undefined ? '' : right[after]} tone={edit.kind === 'equal' ? '' : 'added'} />
        </tr>
      );
    });
  });
  return (
    <section className="reviewDiff" aria-label={'Diff for ' + file.path}>
      <div className="row reviewDiffHeader">
        <h3>{file.path}</h3>
        {total > PAGE_SIZE && <div className="actions">
          <button className="quiet" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
          <small>Rows {pageStart + 1}–{Math.min(total, pageStart + PAGE_SIZE)} of {total}</small>
          <button className="quiet" disabled={pageStart + PAGE_SIZE >= total} onClick={() => setPage(page + 1)}>Next</button>
        </div>}
      </div>
      <div className="reviewScroll">
        <table className="diffTable">
          <thead><tr><th colSpan={2} scope="colgroup">Base commit</th><th colSpan={2} scope="colgroup">Verified changes</th></tr></thead>
          <tbody>{rows}</tbody>
        </table>
      </div>
    </section>
  );
}

function Line({ index, text = '', tone }: { index?: number; text?: string; tone: string }) {
  return <>
    <td className="diffNumber">{index === undefined ? '' : index + 1}</td>
    <td className={'diffLine ' + (index === undefined ? '' : tone)}>
      <code>{text.replace(/\r?\n$/, '')}</code>
      {index !== undefined && !text.endsWith('\n') && <span className="diffEnding">No final newline</span>}
      {tone && text.endsWith('\r\n') && <span className="diffEnding">CRLF</span>}
    </td>
  </>;
}
