import type { components, operations } from './openapi.d.ts';

type Schemas = components['schemas'];
export type Installation = Schemas['Installation'];
export type Repository = Schemas['Repository'];
export type Branch = Schemas['Branch'];
export type Session = Schemas['Session'];
export type Project = Schemas['Project'];
export type Job = Schemas['Job'];
export type Framework = Schemas['Framework'];
export type Batch = Schemas['Batch'];
export type BatchRequest = Schemas['BatchRequest'];
export type BatchReview = Schemas['BatchReview'];
export type DiffFile = Schemas['DiffFile'];
export type Credentials = Schemas['Credentials'];
export type ModelConnection = Schemas['ModelConnection'];
export type ModelSettings = Schemas['ModelSettings'];
type HostedProject = Schemas['HostedProject'];
export type NewProject = Schemas['CreateProject'];
export type Capabilities =
  operations['listCapabilities']['responses'][200]['content']['application/json'];
type Page<T> = { items: T[]; next_cursor?: string };

export type GitHubPage<T> = { items: T[]; next_page?: number };

export class ApiError extends Error {
  code: string;
  constructor(message: string, code: string) {
    super(message);
    this.code = code;
  }
}

export function message(error: unknown) {
  return error instanceof ApiError
    ? error.message
    : 'Cannot reach the service. Check your connection and try again.';
}

export function running(job: Job) {
  return job.status === 'queued' || job.status === 'running';
}

export async function readSession(signal: AbortSignal): Promise<Session | null> {
  const response = await fetch('/api/v1/auth/session', {
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    credentials: 'same-origin',
    cache: 'no-store',
    redirect: 'error',
  });
  if (response.status === 401) return null;
  if (!response.ok) throw new Error('Cannot restore session');
  return response.json();
}

export async function readSignInMode(signal: AbortSignal): Promise<'email' | 'github'> {
  try {
    const response = await fetch('/api/v1/auth/mode', {
      signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]), cache: 'no-store',
    });
    return response.ok && (await response.json()).mode === 'email' ? 'email' : 'github';
  } catch {
    return 'github';
  }
}

export async function requestEmailLink(email: string) {
  const response = await fetch('/api/v1/auth/email/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email }),
    signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) throw new ApiError('Could not request a link. Please try again.', 'email_link');
}

export function client(csrfToken: string, expired: () => void, demo = false, hosted = false) {
  async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
    const init: RequestInit = {
      method,
      cache: 'no-store',
      redirect: 'error',
      credentials: 'same-origin',
      headers: {
        ...(method !== 'GET' ? { 'X-CSRF-Token': csrfToken } : {}),
        ...(body ? { 'Content-Type': 'application/json' } : {}),
        ...(method === 'POST' ? { 'Idempotency-Key': crypto.randomUUID() } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    };
    // Retries reuse the original intent UUID and exact request body.
    for (let attempt = 0; ; attempt++) {
      let response;
      try {
        response = await fetch('/api/v1' + path, { ...init, signal: AbortSignal.timeout(30000) });
      } catch (error) {
        if (!attempt && method === 'POST') continue;
        throw error;
      }
      if (response.status === 401) expired();
      if (!response.ok) {
        if (!attempt && method === 'POST' && response.status >= 500) continue;
        const data = await response.json().catch(() => null);
        if (typeof data?.message !== 'string') throw new Error('Invalid response');
        if (data.code === 'csrf_invalid') expired();
        throw new ApiError(data.message, data.code);
      }
      return response.status === 204 ? (undefined as T) : response.json();
    }
  }

  async function list<T>(path: string): Promise<T[]> {
    const all: T[] = [];
    let cursor: string | undefined;
    do {
      const page: Page<T> = await request(
        path + (cursor ? '?cursor=' + encodeURIComponent(cursor) : ''),
      );
      all.push(...page.items);
      cursor = page.next_cursor;
    } while (cursor);
    return all;
  }

  const project = (id: string) => '/projects/' + encodeURIComponent(id);
  return {
    demo,
    hosted,
    logout: () => request<void>('/auth/logout', 'POST'),
    capabilities: () => request<Capabilities>('/capabilities'),
    installations: (page: number) =>
      request<GitHubPage<Installation>>('/github/installations?page=' + page),
    repositories: (installation: number, page: number) =>
      request<GitHubPage<Repository>>(`/github/installations/${installation}/repositories?page=${page}`),
    branches: (installation: number, repository: number, page: number) =>
      request<GitHubPage<Branch>>(
        `/github/installations/${installation}/repositories/${repository}/branches?page=${page}`,
      ),
    install: () => request<{ url: string }>('/github/install', 'POST'),
    reconnect: (id: string, installation: number) =>
      request<Project>(project(id) + '/installation', 'PUT', { installation_id: installation }),
    projects: () => list<Project>('/projects'),
    create: (body: NewProject) => request<Project>('/projects', 'POST', body),
    createHosted: (body: HostedProject) => request<Project>('/projects/hosted', 'POST', body),
    testModel: (body: ModelConnection) => request<void>('/ai/test', 'POST', body),
    modelSettings: (id: string) => request<ModelSettings>(project(id) + '/ai'),
    saveModel: (id: string, body: ModelConnection) => request<void>(project(id) + '/ai', 'PUT', body),
    project: (id: string) => request<Project>(project(id)),
    githubTokenStatus: (id: string) =>
      request<{ status: 'not_connected' | 'connected' | 'reconnect_required' }>(project(id) + '/github-token'),
    saveGitHubToken: (id: string, token: string) =>
      request<void>(project(id) + '/github-token', 'PUT', { github_token: token }),
    credentials: (id: string, body: Credentials) =>
      request<void>(project(id) + '/credentials', 'PUT', body),
    jobs: (id: string) => list<Job>(project(id) + '/jobs'),
    job: (id: string, jobId: string) => request<Job>(project(id) + '/jobs/' + encodeURIComponent(jobId)),
    submit: (id: string, body: Schemas['JobRequest']) =>
      request<Job>(project(id) + '/jobs', 'POST', body),
    batches: (id: string) => list<Batch>(project(id) + '/batches'),
    batch: (id: string, batchId: string) => request<Batch>(project(id) + '/batches/' + encodeURIComponent(batchId)),
    submitBatch: (id: string, body: BatchRequest) => request<Batch>(project(id) + '/batches', 'POST', body),
    batchReview: (id: string, batchId: string) =>
      request<BatchReview>(project(id) + '/batches/' + encodeURIComponent(batchId) + '/review'),
    batchBaseStatus: (id: string, batchId: string) =>
      request<Schemas['BatchBaseStatus']>(project(id) + '/batches/' + encodeURIComponent(batchId) + '/base-status'),
    publishBatch: (id: string, batchId: string, digest: string, retryOf?: string) =>
      request<Batch>(project(id) + '/batches/' + encodeURIComponent(batchId) + '/publish', 'POST',
        { digest, ...(retryOf ? { retry_of: retryOf } : {}) }),
    framework: (id: string, version: number) =>
      request<Framework>(project(id) + '/frameworks/' + version),
    approve: (id: string, version: number, rules: string) =>
      request<Framework>(project(id) + '/frameworks/' + version + '/approval', 'PUT', { rules }),
  };
}
export type Client = ReturnType<typeof client>;
