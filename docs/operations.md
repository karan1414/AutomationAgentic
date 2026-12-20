# Operating the local MVP

Follow the [quick start](../README.md) first. Run commands at the project root. Use a dedicated host and repositories you trust. The UI binds to loopback. Do not expose it publicly without HTTPS, proper identity provisioning, rate limits, resource quotas and a separate execution host. Keep the Docker control socket away from public-facing processes and generated code.

## Configuration and access

- The API and worker share an encrypted file vault. The API writes it; the worker mounts it read-only. Keep the vault key outside source control. The database contains vault references, rules and test text, not the GitHub or staging password fields. Use encrypted host storage and backup media. Use a dedicated, disposable staging account, not a personal password.
- Server administrators mint one-hour HS256 tokens with `make token OWNER=alice`. The owner is the verified issuer and subject. Anyone with shell access to this deployment can impersonate an owner. Treat the host as privileged. Rotate project credentials from the workspace; replacement requires the full set. Changing application signing or HMAC keys invalidates prior tokens or replay digests.
- Project onboarding checks the authenticated GitHub user, repository ID, branch and available push permission. It does not test writes. For a first run, use a private disposable repository with a README, a protected default branch and no privileged push workflows. The generated branch is `automation/<job UUID>`. Check branch protection and CI secrets before enabling real writes.
- Provider, staging and custom MCP endpoints should be approved HTTPS hosts on port 443. The sandbox uses a private Docker network and a CONNECT proxy that rejects private IPv4 destinations. It does not support private DNS, multi-origin apps or redirected SSO. Never add raw MCP commands to a project. A remote Playwright MCP service must support the browser tools used in [browser.py](../packages/generation/browser.py). Remote browser network restrictions and session disposal must be enforced by that service.
- The model receives sanitised repository excerpts, case instructions and browser observations. Redaction and static patch checks are best effort. Do not use secrets as test inputs or connect confidential repositories to unapproved providers. Test code is untrusted: restrict the account, network and CI even when checks pass.

## Jobs and recovery

Check `docker compose ps`, `docker compose logs --tail 100 worker dispatcher` and `docker compose exec worker celery -A apps.worker.main:app inspect ping`. API health is checked internally at /healthz. A healthy process does not prove that a provider credential is valid. Inspect the workspace for terminal reasons and use the job ID to correlate events.

The dispatcher scans every five seconds. Redis carries job IDs only. The worker renews a one-minute lease every 15 seconds. Duplicate deliveries cannot claim a job simultaneously. If a worker dies, the next attempt reuses its base commit and rules. After three attempts or 30 minutes, a pending commit gets a final reconciliation opportunity. On a publication error, check the recorded branch and all PR states before submitting a new request. Never force push over unexpected commits.

```sh
docker compose exec db psql -U migration_owner -d automation -c \
 "SELECT status,stage,count(*),min(created_at) AS oldest FROM jobs WHERE finished_at IS NULL GROUP BY status,stage;"
docker compose exec db psql -U migration_owner -d automation -c \
 "SELECT error_code,count(*) FROM jobs WHERE finished_at > now()-interval '1 day' GROUP BY error_code;"
```

Investigate queue age approaching 30 minutes, repeated lease expirations and publication failures. Cron alerts are not provisioned. The sandbox reaper removes expired job containers and networks. The trusted worker normally removes its checkout on exit; after a hard kill check for orphaned temporary files. Stop with `make down` to remove service containers, not the named volumes.

## Backup and restore

Keep PostgreSQL, the encrypted vault and the original keys together as a consistent set, but protect the keys separately. Stop writes during a backup. Use a private directory outside the repo and an encrypted backup destination.

```sh
umask 077
backup=$(mktemp -d "$HOME/automation-backup.XXXXXXXX")
docker compose stop web api dispatcher worker
docker compose exec -T db pg_dump -Fc -U migration_owner automation > "$backup/data.dump"
docker compose run --rm -T --no-deps api tar -C /vault -cf - . > "$backup/vault.tar"
docker compose up -d --wait
```

To restore on a **fresh** deployment, securely restore the same environment keys and passwords, start just the database with `docker compose up -d --wait db` (this creates roles and schema), then run:

```sh
docker compose exec -T db pg_restore -U migration_owner -d automation --data-only --single-transaction --disable-triggers --exit-on-error < "$backup/data.dump"
docker compose run --rm -T --no-deps api tar -C /vault -xf - < "$backup/vault.tar"
docker compose exec -T db psql -U migration_owner -d automation -c 'SELECT * FROM project_versions;'
```

Restore only a trusted backup. The data-only restore temporarily disables triggers because jobs and frameworks reference one another. Check owner IDs, pinned versions and pending publications against GitHub before starting workers. Restore the same schema version; the initial migration runs only when the database volume is first created.
