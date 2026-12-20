# Agent 7 — Durable jobs, secrets and isolation

**Own:** infra/ and packages/runtime/. Use the API team's storage methods and lead's worker entry point. Follow the [trust model](../architecture.md#trust-and-operation).

1. Supply local Compose configuration for web, API, PostgreSQL, Redis, dispatcher and worker. Document startup, health checks, migrations, backup/restore, shutdown and deployment. Supply placeholders, not real keys.
2. Implement the vault interface, profile registry and sandbox launcher. Separate GitHub, browser, model and test capabilities. Enforce outbound network restrictions, isolated storage, bounded runtime and cleanup outside the model. Never expose the host Docker socket to generated code.
3. Dispatch queued IDs, renew leases, recover expired work and emit safe metrics. Implement graceful shutdown and bounded retries with the [lease rules](../../contracts/workflow.md#consistency-rules).

**Done when:** broker downtime, duplicated messages, stopped workers and restart during publication recover without duplicate PRs. Demonstrate that code cannot read another job's files, GitHub token, host socket or cloud metadata. Verify a backup restores approved versions and outstanding work.
