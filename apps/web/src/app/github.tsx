import { useEffect, useState, type ReactNode } from 'react';
import { ArrowUpRight, GitBranch, RefreshCw } from 'lucide-react';
import { ApiError, message, type Client, type GitHubPage } from '../api';

// Only a navigation hint. On return, the project must be in the signed-in user's list.
export const setupReturn = 'aa.github.return';

function githubURL(url?: string) {
  return url?.startsWith('https://github.com/') ? url : undefined;
}

export function GitHubError({ error }: { error: unknown }) {
  return (
    <div role="alert">
      {typeof error === 'string' ? error : message(error)}{' '}
      {error instanceof ApiError && error.code === 'access_denied' && (
        <>
          Check your repository permissions or{' '}
          <a href="/api/v1/auth/github/start">reauthorize GitHub</a>.
        </>
      )}
    </div>
  );
}

// A selection owns its child controls. Changing a parent unmounts the old
// subtree so even an out-of-order response cannot restore stale options.
function Choices<T>({
  label, name, load, value, title, empty, children, autoSelect = false,
}: {
  label: string;
  name: string;
  load: (page: number) => Promise<GitHubPage<T>>;
  value: (item: T) => string;
  title: (item: T) => string;
  empty: ReactNode;
  children: (selected: T) => ReactNode;
  autoSelect?: boolean;
}) {
  const [items, setItems] = useState<T[]>([]);
  const [selected, setSelected] = useState('');
  const [page, setPage] = useState(1);
  const [next, setNext] = useState<number>();
  const [error, setError] = useState<unknown>();
  const [pending, setPending] = useState(true);

  useEffect(() => {
    let active = true;
    setPending(true);
    // The parent keys each list by its GitHub IDs; a new page appends to that list.
    load(page).then((data) => {
      if (!active) return;
      setItems((previous) => [...previous, ...data.items]);
      setNext(data.next_page);
      setPending(false);
    }).catch((e) => {
      if (active) {
        setError(e);
        setPending(false);
      }
    });
    return () => { active = false; };
  }, [page]);

  if (error) return <GitHubError error={error} />;
  if (pending && !items.length) return <small role="status">Loading {label.toLowerCase()}…</small>;
  if (!items.length && !next) return <>{empty}</>;
  const current = items.find((item) => value(item) === selected)
    ?? (autoSelect || (items.length === 1 && !next) ? items[0] : undefined);
  return (
    <>
      <label>
        {label}
        <select required name={name} value={current ? value(current) : ''}
          onChange={(event) => setSelected(event.target.value)}>
          <option value="" disabled>Choose {label.toLowerCase()}</option>
          {items.map((item) => <option key={value(item)} value={value(item)}>{title(item)}</option>)}
        </select>
      </label>
      {next && (
        <button className="quiet more" aria-label={'Load more: ' + label} type="button" disabled={pending} onClick={() => setPage(next)}>
          {pending ? 'Loading…' : 'Load more options'}
        </button>
      )}
      {current && <div className="stack" key={name === 'base_branch' ? name : value(current)}>{children(current)}</div>}
    </>
  );
}

export function GitHubAccess({
  api, projectId, children,
}: {
  api: Client;
  projectId?: string;
  children: ReactNode;
}) {
  const [revision, setRevision] = useState(0);
  const [installing, setInstalling] = useState(false);
  const [error, setError] = useState<unknown>();

  async function install() {
    if (installing) return;
    setInstalling(true);
    setError(undefined);
    try {
      const url = githubURL((await api.install()).url);
      if (!url) throw new Error('Invalid GitHub URL');
      sessionStorage.setItem(setupReturn, projectId ?? 'new');
      window.location.assign(url);
    } catch (e) {
      setError(e);
      setInstalling(false);
    }
  }

  return (
    <>
      <div className="row">
        <h2><GitBranch /> {api.demo ? 'Local demo' : 'GitHub access'}</h2>
        <div className="actions">
          <button type="button" className="quiet" onClick={() => setRevision((v) => v + 1)}>
            <RefreshCw /> Refresh access
          </button>
          {!api.demo && <button type="button" className="outline" disabled={installing} onClick={install}>
            {installing ? 'Opening GitHub…' : 'Install GitHub App'} <ArrowUpRight />
          </button>}
        </div>
      </div>
      {!!error && <GitHubError error={error} />}
      <Choices
        key={revision}
        label={api.demo ? 'Source' : 'GitHub account'}
        name="installation_id"
        load={api.installations}
        value={(item) => String(item.id)}
        title={(item) => item.account}
        empty={<p>Install the app on the account that owns your repository. For an organization, ask an administrator to approve the installation, then refresh access.</p>}
      >
        {(installation) => (
          <>
            {api.demo ? <p>Save GitHub access in the project to use the live repository and create draft PRs.</p> : <div className="meta">
              {githubURL(installation.manage_url) && (
                <a href={installation.manage_url} target="_blank" rel="noopener noreferrer">
                  Manage access <ArrowUpRight />
                </a>
              )}{' '}
              Grant read and write access to Contents and Pull requests for the selected repository.
            </div>}
            {projectId ? children : (
              <Choices
                label="Repository"
                name="github_repo_id"
                load={(page) => api.repositories(installation.id, page)}
                value={(item) => String(item.id)}
                title={(item) => item.full_name}
                empty={<p>No writable repositories found. Check your access and ask an administrator to approve any pending changes.</p>}
              >
                {(repository) => (
                  <Choices
                    label="Base branch"
                    name="base_branch"
                    load={async (page) => {
                      const data = await api.branches(installation.id, repository.id, page);
                      // GitHub orders branch pages by name. Its default may not be on page one.
                      const items = data.items.filter((branch) => branch.name !== repository.default_branch);
                      if (page === 1 && data.items.length)
                        items.unshift({ name: repository.default_branch });
                      return { ...data, items };
                    }}
                    value={(item) => item.name}
                    title={(item) => item.name}
                    autoSelect
                    empty={<p>No branches found. Create an initial commit in this repository.</p>}
                  >
                    {() => children}
                  </Choices>
                )}
              </Choices>
            )}
          </>
        )}
      </Choices>
    </>
  );
}
