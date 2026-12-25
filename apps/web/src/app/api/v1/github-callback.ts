// Next's generic rewrite proxy logs the full target on connection failure.
// Keep the single-use GitHub code and state out of those logs, even on outages.
export async function githubCallback(request: Request, path: string, failure: string) {
  const target = new URL(path, process.env.API_ORIGIN || 'http://127.0.0.1:8000');
  target.search = new URL(request.url).search;
  const headers = new Headers({ 'Cache-Control': 'no-store', Location: failure });
  try {
    const response = await fetch(target, {
      headers: { cookie: request.headers.get('cookie') ?? '' },
      redirect: 'manual',
      cache: 'no-store',
      signal: AbortSignal.timeout(45000),
    });
    const location = response.headers.get('location');
    if (response.status === 303 && location) {
      headers.set('Location', location);
      for (const cookie of response.headers.getSetCookie()) headers.append('Set-Cookie', cookie);
    }
  } catch {
    // Only a fixed local error is returned to the browser.
  }
  return new Response(null, { status: 303, headers });
}
