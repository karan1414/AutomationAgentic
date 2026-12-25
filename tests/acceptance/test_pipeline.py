"""HTTP -> PostgreSQL -> leased workflow -> MCP -> Docker -> Git data API.

Only the model replies and GitHub HTTP transport are scripted in the live fixture matrix.
"""

import json
import os
import subprocess
from contextlib import contextmanager
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from apps.api.main import create_app
from apps.api.tests import test_api
from apps.api.tests.test_api import API, SAMPLE, settings
from apps.worker.flow import process
from packages.core import Report
from packages.generation import Agent
from packages.github.app import GitHubApp, InstallationRepository
from packages.github.test_app import USER_ID, RemoteApp
from packages.github.test_github import COMMIT, REPO, SOURCE, SPEC, FakeRemote
from packages.hermes import Hermes
from packages.runtime.vault import FileVault
from packages.verification import Runner
from tests.fixtures import LOGIN_HTML, PASSWORD, USERNAME, login_site, make_repo

store = test_api.store
FEATURE = """Feature: Account
  Scenario: Login
    Given the staging sign-in page
    When I log in
    Then Dashboard is visible"""
MANUAL = "I log in. Dashboard is visible"
CREDS = {"username": USERNAME, "password": PASSWORD}


class FixtureRemote(FakeRemote):
    def __init__(self, repo):
        super().__init__()
        self.archive = subprocess.check_output(
            ["git", "archive", "--format=tar.gz", "--prefix=repo/", "HEAD"], cwd=repo
        )
        self.files = {}

    def __call__(self, request):
        if request.method != "POST":
            return super().__call__(request)
        self.writes.append(request.url.path)
        data = json.loads(request.content)
        if request.url.path.endswith("/git/trees"):
            self.files = {row["path"]: row["content"] for row in data["tree"]}
            return httpx.Response(201, json={"sha": "d" * 40})
        if request.url.path.endswith("/git/commits"):
            assert data["parents"] == [SOURCE]
            return httpx.Response(201, json={"sha": COMMIT})
        if request.url.path.endswith("/git/refs"):
            assert data["ref"] == "refs/heads/" + self.branch and not self.remote
            self.remote = COMMIT
            return httpx.Response(201, json={"object": {"sha": COMMIT}})
        assert request.url.path.endswith("/pulls") and self.remote and not self.pr
        self.pr = dict(
            body=data["body"],
            draft=data["draft"],
            html_url=REPO.repository_url + "/pull/7",
            head=dict(ref=self.branch, sha=COMMIT, repo=dict(id=42)),
            base=dict(ref="main", repo=dict(id=42)),
        )
        # Simulate lost acknowledgement after the actual PR write.
        raise httpx.ReadTimeout("synthetic interruption")


def fixture_spec(existing):
    code = "import { test, expect } from '@playwright/test';\n"
    if existing:
        code += "import { LoginPage } from '../pages/LoginPage';\n"
    code += "test('account',async ({page}) => {\n"
    if existing:
        code += "await new LoginPage(page).signIn(process.env.TEST_USERNAME!, process.env.TEST_PASSWORD!);\n"
    else:
        code += """await page.goto('/');
        await page.getByLabel('Username').fill(process.env.TEST_USERNAME!);
        await page.getByLabel('Password').fill(process.env.TEST_PASSWORD!);
        await page.getByRole('button', {name:'Sign in'}).click();"""
    return code + "await expect(page.getByRole('heading')).toHaveText('Dashboard'); });"


class Model(Hermes):
    def __init__(self, existing):
        super().__init__(CREDS)
        self.existing = existing
        self.actions = iter(
            [
                dict(operation="fill", strategy="label", name="Username", value="$username"),
                dict(operation="fill", strategy="label", name="Password", value="$password"),
                dict(operation="click", role="button", name="Sign in"),
                dict(operation="verify", role="heading", name="Dashboard"),
                dict(operation="done"),
            ]
        )

    def _run(self, prompt):
        assert PASSWORD not in prompt and USERNAME not in prompt
        data = json.loads(prompt.split("\nInput: ", 1)[1])
        if "source" in data:
            return json.dumps({"text": "Proposed layout: tests/"})
        if "input" in data:
            return json.dumps({"steps": ["I log in"], "outcomes": ["Dashboard is visible"]})
        if "tree" in data:
            return json.dumps(next(self.actions))
        assert data["rules"] == "Approved: reuse page objects."
        assert ("class LoginPage" in data["current_code"]) == self.existing
        assert "Dashboard" in str(data["verified_steps"]["locators"])
        return json.dumps(
            dict(
                files={SPEC: fixture_spec(self.existing)},
                tests=[SPEC],
                mapping={"Dashboard is visible": "account"},
                reused=["LoginPage.signIn"] if self.existing else [],
            )
        )


class ScriptedRunner:
    def __init__(self, decision):
        self.decision = decision

    def verify(self, snapshot, patch, evidence):
        return Report(self.decision, patch.digest(), "Check outcome", executed=1)


def exercise(store, tmp_path, existing, kind, decision, monkeypatch):
    remote = FixtureRemote(make_repo(tmp_path / "source", existing))
    vault = FileVault(tmp_path / "vault", Fernet.generate_key())
    provider = RemoteApp(remote)
    provider.configure(tmp_path, monkeypatch)
    monkeypatch.setenv("VAULT_KEY", Fernet.generate_key().decode())
    access = GitHubApp(store, transport=provider.transport)
    with login_site() as url:
        live = decision in ("live", "defect")
        if live:
            # Serve the same local page inside the isolated browser runner. The injected
            # HTTP server and loopback bypass exist only in this test, not in the patch.
            from packages import verification
            from packages.runtime.sandbox import sandbox, upload

            @contextmanager
            def local_site(*args):
                with sandbox(*args) as box:
                    page = (
                        LOGIN_HTML.replace("Dashboard", "Wrong page")
                        if decision == "defect"
                        else LOGIN_HTML
                    )
                    upload(box.container, {"login.html": page})
                    box.container.exec_run(
                        [
                            "node",
                            "-e",
                            """
                    const body=require('fs').readFileSync('/tmp/login.html');
                    require('http').createServer((req,res)=>{
                      res.setHeader('Content-Type','text/html');res.end(body)
                    }).listen(8181,'127.0.0.1')""",
                        ],
                        detach=True,
                    )
                    yield box

            monkeypatch.setattr(verification, "sandbox", local_site)
            monkeypatch.setattr(
                verification,
                "WRAPPER",
                verification.WRAPPER.replace(
                    "server: process.env.PLAYWRIGHT_PROXY",
                    "server: process.env.PLAYWRIGHT_PROXY, bypass:'127.0.0.1'",
                ),
            )
        else:

            async def inspect(*_):
                return ["verify Dashboard"]

            monkeypatch.setattr("packages.generation.inspect_case", inspect)

        @contextmanager
        def deps(project):
            assert vault.get(project["secret_ref"]) == CREDS
            agent = Agent({**project, "staging_url": url}, CREDS, model=Model(existing))
            runner = (
                Runner({"staging_url": "http://127.0.0.1:8181"}, CREDS)
                if live
                else ScriptedRunner(decision)
            )
            yield InstallationRepository(access, project), agent, runner, (PASSWORD,)

        origin = "https://workspace.example.org"
        config = replace(
            settings(store.dsn),
            public_origin=origin,
            github_client_id="fixture",
            github_client_secret="fixture",
            github_allowed_user_ids=frozenset({USER_ID}),
            allow_local_bearer=False,
        )
        app = create_app(config, vault=vault, github_app=access, oauth_transport=provider.transport)
        with TestClient(app, base_url=origin, follow_redirects=False) as api:
            start = api.get("/api/v1/auth/github/start")
            state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
            callback = api.get(
                "/api/v1/auth/github/callback", params={"code": "fixture", "state": state}
            )
            assert callback.headers["location"] == origin + "/"
            session = api.get("/api/v1/auth/session").json()
            api.headers.update(
                {
                    "Origin": origin,
                    "X-CSRF-Token": session["csrf_token"],
                    "Idempotency-Key": str(uuid4()),
                }
            )
            result = api.post(
                API,
                json={
                    **SAMPLE,
                    "github_repo_id": REPO.github_repo_id,
                    "installation_id": 1,
                    "credentials": CREDS,
                },
            )
            assert result.status_code == 201, result.text
            path = API + "/" + result.json()["id"]
            jobs = path + "/jobs"
            job = api.post(jobs, json={"kind": "analysis"}).json()
            process(job["id"], store, deps)
            assert api.get(jobs + "/" + job["id"]).json()["status"] == "succeeded"
            assert api.put(
                path + "/frameworks/1/approval", json={"rules": "Approved: reuse page objects."}
            ).is_success
            h = {"Idempotency-Key": str(uuid4())}
            payload = {
                "kind": "generation",
                "input_type": kind,
                "input_text": FEATURE if kind == "feature" else MANUAL,
            }
            job = api.post(jobs, headers=h, json=payload).json()
            remote.branch = "automation/" + job["id"]
            process(job["id"], store, deps)
            process(job["id"], store, deps)
            result = api.post(jobs, headers=h, json=payload).json()
            assert result["id"] == job["id"]
            expected = {
                "defect": "draft_pr",
                "draft": "draft_pr",
                "repair": "failed",
                "block": "blocked",
            }.get(decision, "succeeded")
            assert result["status"] == expected, result
            if expected in ("failed", "blocked"):
                assert provider.scopes == [{"contents": "read"}] * 2
                assert not remote.writes
                assert result["repairs"] == (2 if decision == "repair" else 0)
                return
            assert provider.scopes == [{"contents": "read"}] * 2 + [
                {"contents": "write", "pull_requests": "write"}
            ]
            assert remote.pr["draft"] is True
            assert result["test_result"] == ("passed" if expected == "succeeded" else "failed")
            assert len(remote.writes) == 4 and ("package-lock.json" in remote.files) != existing
            assert ("new LoginPage(page)" in remote.files[SPEC]) == existing
            assert PASSWORD not in str(remote.files) + str(result) + str(remote.pr)


@pytest.mark.parametrize("decision", ["pass", "draft", "repair", "block"])
def test_http_worker(store, tmp_path, decision, monkeypatch):
    exercise(store, tmp_path, True, "feature", decision, monkeypatch)


@pytest.mark.skipif(
    not os.getenv("CHECK_DOCKER"), reason="requires Docker, npm registry and local MCP"
)
@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("kind", ["feature", "test_case"])
def test_real_browser_matrix(store, tmp_path, existing, kind, monkeypatch):
    exercise(store, tmp_path, existing, kind, "live", monkeypatch)


@pytest.mark.skipif(
    not os.getenv("CHECK_DOCKER"), reason="requires Docker, npm registry and local MCP"
)
def test_reproducible_product_failure_stays_draft(store, tmp_path, monkeypatch):
    exercise(store, tmp_path, True, "feature", "defect", monkeypatch)
