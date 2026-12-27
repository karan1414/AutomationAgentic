import { githubCallback } from '../../../github-callback';

export function GET(request: Request) {
  return githubCallback(request, '/api/v1/auth/email/callback', '/?auth_error=email_expired');
}
