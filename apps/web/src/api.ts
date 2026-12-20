import type { components, operations } from './openapi.d.ts';

type Schemas = components['schemas'];
export type Project = Schemas['Project'];
export type Job = Schemas['Job'];
export type Framework = Schemas['Framework'];
export type Credentials = Schemas['Credentials'];
export type NewProject = Schemas['CreateProject'];
export type Capabilities =
  operations['listCapabilities']['responses'][200]['content']['application/json'];
type Page<T> = { items: T[]; next_cursor?: string };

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

export function client(token: string, expired: () => void) {
  async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
    const init: RequestInit = {
      method,
      cache: 'no-store',
      redirect: 'error',
      credentials: 'omit',
      headers: {
        Authorization: 'Bearer ' + token,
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
    capabilities: () => request<Capabilities>('/capabilities'),
    projects: () => list<Project>('/projects'),
    create: (body: NewProject) => request<Project>('/projects', 'POST', body),
    project: (id: string) => request<Project>(project(id)),
    credentials: (id: string, body: Credentials) =>
      request<void>(project(id) + '/credentials', 'PUT', body),
    jobs: (id: string) => list<Job>(project(id) + '/jobs'),
    job: (id: string, jobId: string) => request<Job>(project(id) + '/jobs/' + encodeURIComponent(jobId)),
    submit: (id: string, body: Schemas['JobRequest']) =>
      request<Job>(project(id) + '/jobs', 'POST', body),
    framework: (id: string, version: number) =>
      request<Framework>(project(id) + '/frameworks/' + version),
    approve: (id: string, version: number, rules: string) =>
      request<Framework>(project(id) + '/frameworks/' + version + '/approval', 'PUT', { rules }),
  };
}
export type Client = ReturnType<typeof client>;
