# GitHub access delivery checklist

Tracks [the implementation plan](github-access-plan.md). Status distinguishes tested behavior from operator setup and external verification.

| Requirement | Status | Evidence or next check |
|---|---|---|
| 1. Separate GitHub Apps, callback, fixed origin, pilot allowlist | External | Development and hosted registration required |
| 1. Versioned migration, fresh schema, grants, legacy binding | Tested | Restore populated copy and verify immutable owner and approvals |
| 2. OAuth state, PKCE, identity, safe redirects and expiry | Tested | Positive and negative callback tests |
| 2. Session digest, rotation, CSRF, expiry, logout, cleanup | Tested | Check replay, HTTPS cookie flags, disabled users |
| 3. Browser sign-in, refresh, cancellation and logout | Tested | Test through Next.js proxy and Playwright |
| 3. API contract, generated types, dev-only bearer, isolation | Tested | Validate contract and owner boundaries |
| 4. Registration permissions, setup return and organization approval | In progress | Operator configuration plus simulated callbacks |
| 4. Encrypted user authorization and refresh | In progress | Rotation, concurrency, revocation |
| 4. Discovery, pagination and picker | In progress | Test access denied and empty states |
| 4. Canonical repository, branch and owner binding | In progress | Reject forged IDs and read-only access |
| 5. Short-lived installation token, checkout, publication, recovery | In progress | Confirm access before writes and prevent duplicates |
| 5. Signed events, deduplication, revocation and reconnect | In progress | Reject tampering, handle missed events |
| 5. Legacy project cutover and removal of token fields | In progress | Preserve staging secrets, rules and job history |
| Both draft outcomes, blocked requests | Pending | Controlled pipeline matrix |
| Hosted OrangeHRM run with two accounts | External | Needs HTTPS deployment, registrations and consent |
| AI isolation, rate, concurrency and spend controls | In progress | Check quota enforcement and credential boundaries |
| Deployment, monitoring, backup and rollback | Pending | Document operator steps and residual risks |

Release 1: 87 Python tests passed, 1 optional skip. Six web unit and six browser tests passed. HTTPS smoke exercised GitHub redirects with a scripted exchange through Next.js, FastAPI and the restricted PostgreSQL role; live consent remains external.
