import { githubCallback } from '../../github-callback';

export function GET(request: Request) {
  return githubCallback(request, '/api/v1/github/setup', '/?installation=failed');
}
