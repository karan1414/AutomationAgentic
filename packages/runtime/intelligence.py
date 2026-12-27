import json
import os
from dataclasses import asdict
from urllib.parse import urlsplit

from packages.core import AnalysisResult, Evidence, Failure, Patch, RepositoryFindings
from packages.core.profiles import endpoints
from packages.runtime.model import ModelConnection
from packages.runtime.sandbox import AGENT, sandbox, upload


class IsolatedAgent:
    def __init__(self, project, credentials, model: ModelConnection | None = None):
        self.model = model
        self.project = {
            key: project[key] for key in ("provider", "language", "staging_url", "mcp_config")
        }
        self.credentials = {
            k: v for k, v in credentials.items() if k in ("username", "password", "mcp_token")
        }

    def call(self, action, snapshot=None, **params):
        if self.model:
            model = self.model.environment()
        else:
            model = {k: os.environ.get(k, "") for k in ("HERMES_API_KEY", "HERMES_MODEL")}
            model["HERMES_BASE_URL"] = os.getenv("HERMES_BASE_URL", "https://api.openai.com/v1")
        if not all(model.values()):
            raise Failure("internal_error", "Set HERMES_MODEL and HERMES_API_KEY on the worker.")
        hosts = [urlsplit(model["HERMES_BASE_URL"]).hostname]
        if action == "inspect":
            registry = endpoints()
            profile = self.project["mcp_config"]["profile"]
            if profile not in registry:
                raise Failure("mcp_unavailable", "MCP profile is no longer available.")
            endpoint = registry[profile]
            hosts.append(urlsplit(endpoint or self.project["staging_url"]).hostname)
            if endpoint:
                model["MCP_SERVERS"] = f"{profile}={endpoint}"
        data = dict(
            model=model,
            project=self.project,
            action=action,
            credentials=self.credentials if action == "inspect" else {},
            sha=snapshot.sha if snapshot else "",
            **params,
        )
        with sandbox(AGENT, hosts, 1500) as box:
            if snapshot:
                box.load(snapshot.root)
            upload(box.container, {"input.json": json.dumps(data)})
            if box.execute(["python", "-m", "packages.runtime.bridge"], cwd="/app", timeout=1400):
                raise Failure(
                    "internal_error",
                    f"Agent process failed during {action}. Check model and image configuration.",
                )
            result = json.loads(box.run(["cat", "/tmp/result.json"], cwd="/app", limit=1_000_000))
            if "error" in result:
                raise Failure(result["error"], result["summary"])
            return result["result"]

    def analyse(self, snapshot):
        result = self.call("analyse", snapshot)
        return AnalysisResult(result["proposed_rules"], RepositoryFindings(**result["findings"]))

    def retrieve(self, snapshot, rules, scenario):
        return self.call("retrieve", snapshot, rules=rules, scenario=asdict(scenario))

    def inspect(self, scenario, candidates):
        return Evidence(**self.call("inspect", scenario=asdict(scenario), candidates=candidates))

    def generate(self, snapshot, rules, scenario, candidates, evidence, prior, diagnostics):
        return Patch(
            **self.call(
                "generate",
                snapshot,
                scenario=asdict(scenario),
                rules=rules,
                candidates=candidates,
                evidence=asdict(evidence),
                prior=asdict(prior) if prior else None,
                diagnostics=diagnostics,
            )
        )
