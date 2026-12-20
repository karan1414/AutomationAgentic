# Lead — contracts and integration

**Own:** root workspace and CI configuration, contracts, docs, packages/core/ and apps/worker/. Start from the [assignment map](README.md).

1. Set up the Python workspace and web build entry points. Convert the [worker interfaces](../../contracts/workflow.md#worker-interfaces) into typed protocols, result types and errors. Supply fakes for GitHub, storage, model, browser, vault and verification. Share a local test command before parallel work starts.
2. Implement the fixed analysis and generation sequences. Only the orchestrator moves stages, counts repairs and calls the publisher. The API owns approval. Bind the worker to the pinned version, not a live chat.
3. Integrate adapters behind the same protocols. Wire CI to check OpenAPI, run the migration in an empty database and run the module and acceptance tests. Resolve contract changes in documentation, schema, client and tests together.

**Done when:** a fake run reaches every terminal status; publication is unreachable without verification; both live sample repositories meet [release checks](08-quality.md). Report live dependencies that were unavailable separately from passed checks.
