# /// script
# requires-python = ">=3.11"
# dependencies = ["openapi-spec-validator==0.9.0", "pyyaml==6.0.5", "jsonschema[format]==4.26.0"]
# ///
"""Validate the OpenAPI contract, its examples and critical negative cases offline."""

from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate

spec = yaml.safe_load(Path(__file__).with_name("openapi.yaml").read_text())
validate(spec)
schemas = spec["components"]["schemas"]
root = Draft202012Validator(spec, format_checker=FormatChecker())
checks = 0


def check(schema, data, valid=True):
    global checks
    if isinstance(schema, str):
        schema = schemas[schema]
    validator = root.evolve(schema=schema)
    if valid:
        validator.validate(data)
    elif validator.is_valid(data):
        raise AssertionError(f"Unexpectedly accepted: {data}")
    checks += 1


def examples(node):
    if isinstance(node, dict):
        if "schema" in node and "example" in node:
            check(node["schema"], node["example"])
        if "schema" in node and "examples" in node:
            for example in node["examples"].values():
                check(node["schema"], example["value"])
        for child in node.values():
            examples(child)
    elif isinstance(node, list):
        for child in node:
            examples(child)


examples(spec)
for schema in schemas.values():
    for example in schema.get("examples", []):
        check(schema, example)

request = spec["paths"]["/projects"]["post"]["requestBody"]["content"]["application/json"][
    "example"
]
job = schemas["Job"]["examples"][0]
project = {key: value for key, value in request.items() if key != "credentials"}
project.update(
    repository_url="https://github.com/example/store",
    github_connected=True,
    id=job["project_id"],
    created_at=job["created_at"],
    base_branch="main",
    mcp_config={"profile": "managed-playwright"},
)
check("Session", {"login": "pilot", "github_id": 1, "csrf_token": "example"})
check("Session", {"login": "pilot", "github_id": 1, "access_token": "bad"}, False)
check("Project", project)
check("Project", {**project, "credentials": request["credentials"]}, False)
check("CreateProject", {**request, "language": "java"}, False)
check("CreateProject", {**request, "mcp_config": {"profile": "x", "command": "run"}}, False)
check("Credentials", {"username": "no-password"}, False)
check("Credentials", {"github_token": "no longer accepted"}, False)
check("CreateProject", {**request, "repository_url": "https://github.com/other/sample"}, False)
check("CreateProject", {**request, "installation_id": 0}, False)
check("CreateProject", {**request, "github_repo_id": 2**53}, False)
check(
    "Project",
    {k: v for k, v in project.items() if k != "installation_id"} | {"github_connected": False},
)
check("CreateProject", {k: v for k, v in request.items() if k != "credentials"})
check("JobRequest", {"kind": "analysis", "input_text": "unexpected"}, False)
check("JobRequest", {"kind": "generation", "input_type": "feature", "input_text": " "}, False)
check("Job", {**job, "test_result": "failed"}, False)
check("Job", {**job, "repairs": 3}, False)
check("Job", {**job, "kind": "analysis"}, False)
check("Job", {**job, "status": "draft_pr", "test_result": "failed"})
check("Job", {k: v for k, v in job.items() if k != "framework_version"}, False)
analysis = {k: v for k, v in job.items() if k not in ("commit_sha", "test_result", "pr_url")}
analysis.update(kind="analysis", stage="analyse")
check("Job", analysis)
framework = dict(
    project_id=job["project_id"],
    version=1,
    analysis_id=analysis["id"],
    source_sha=job["base_sha"],
    proposed_rules="Reuse login.",
    approved=False,
    created_at=job["created_at"],
)
check("Framework", framework)
check("Framework", {**framework, "approved": True}, False)
print(f"OpenAPI valid; {checks} payload checks passed.")
