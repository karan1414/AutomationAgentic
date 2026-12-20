# Agent 6 — Test execution and repair decisions

**Own:** packages/verification/. Implement verify using the runtime sandbox and [terminal outcomes](../../contracts/workflow.md#publication-and-recovery). Start with known good, broken and unsafe fixture patches.

1. Validate changed paths, file types, symlinks, secrets and setup changes before execution. Apply the patch to a clean snapshot and compute its digest. Reject weakened assertions, removed coverage or injected skips. Check the scenario mapping against the original expected outcomes.
2. Use approved command profiles, not model-supplied shell strings. Install from the lockfile, run applicable lint and type checks, then run affected tests. Capture sanitised diagnostics, discovered/executed counts and scenario results. Detect no-op runs, timeouts and unavailable environments.
3. Return pass, repair, draft, block or fail. Suggest repair only for likely code faults; the lead enforces the two-repair budget. A safe reproducible product discrepancy can be a draft. Missing infrastructure is not a product failure.

**Done when:** a changed patch invalidates evidence; zero, skipped and partial runs cannot pass. A known defect retains its assertion. Network denial, timeouts and secret-bearing diffs produce no publishable result. Verify cleanup on every exit.
