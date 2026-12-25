import { githubCallback } from '../../../github-callback';

export function GET(request: Request) {
  return githubCallback(request, '/api/v1/auth/github/callback', '/?auth_error=failed');
}
