# Development agent assignments

These are separate work packages, not nine processes to deploy. Start with the lead. Give each implementer its linked brief and this page. Paths below are **planned ownership**, not existing runtime code. Work can proceed with test doubles once the lead supplies interfaces.

| Owner | Write scope | Live dependency |
|---|---|---|
| [Lead: integration](00-lead.md) | Root build files, contracts, docs, shared Python types and worker orchestration | None |
| [1: Web app](01-web.md) | apps/web/ | 2 for live API |
| [2: API and persistence](02-api.md) | apps/api/, packages/store/, database/ | 3 for repository checks, 7 for secrets |
| [3: GitHub](03-github.md) | packages/github/ | 7 for credential access, 6 for publication evidence |
| [4: Hermes and analysis](04-hermes.md) | packages/hermes/ | 3 for snapshots |
| [5: Browser and generation](05-generation.md) | packages/generation/ | 4 for model adapter and retrieval, 7 for sandbox |
| [6: Verification](06-verification.md) | packages/verification/ | 5 for real patches, 7 for isolation |
| [7: Runtime](07-runtime.md) | infra/, packages/runtime/ | 2 for durable job operations |
| [8: Quality and security](08-quality.md) | tests/acceptance/, tests/fixtures/ | Integrated system for final run |

## Integration order

1. **Foundation:** lead defines typed interfaces and one fake workflow. Agent 8 supplies the sample site, repositories and expected outcomes.
2. **Parallel work:** 1, 2, 3, 4 and 7 build against the contracts. Agents 5 and 6 can test against recorded snapshots and fixture patches. With fewer slots, prioritise 2, 3 and 4.
3. **First live milestone:** run checkout → analysis → edited approval → generation → verification on the existing suite. Keep GitHub writes mocked until a designated test repo and test credentials are available.
4. **Release check:** repeat in the README-only repo, enable the test publisher, then run interruption and isolation tests. Lead reconciles failures before enabling other stacks.

## Shared handoff

Read the [architecture](../architecture.md) and [workflow](../../contracts/workflow.md) first. HTTP producers and consumers also read [OpenAPI](../../contracts/openapi.yaml); persistence work uses the [schema](../../database/schema.sql). Keep unit tests in the owning directory. Send shared interface changes to the lead with one failing example instead of editing another owner's files. Return changed paths, commands and outcomes, mocked versus live dependencies, and unresolved risks. Never include credentials or raw traces.
