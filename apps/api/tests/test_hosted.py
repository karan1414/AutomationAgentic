"""Exercise the hosted pilot against PostgreSQL and scripted external providers."""

import base64
import hashlib
import json
import os
from dataclasses import asdict, replace
from shutil import copytree, ignore_patterns
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from apps.api.main import create_app
from apps.api.tests.test_api import check, settings, store  # noqa: F401
from packages.core import Repo, RepositoryFindings
from packages.runtime.vault import FileVault
from tests.fixtures import PASSWORD, USERNAME, make_repo, runner_login_site

ORIGIN = "https://pilot.example.org"
SUPABASE = "https://example.supabase.co"
REPO = Repo(123, "https://github.com/example/sandbox", "trial")
ALICE = "alice@example.org"
BOB = "bob@example.org"
SUBJECTS = {ALICE: UUID(int=1), BOB: UUID(int=2)}
OPENAI = {"provider": "openai", "model": "gpt-example", "api_key": "openai-private-value"}
AZURE = {
    "provider": "azure_openai",
    "model": "team-deployment",
    "endpoint": "https://resource.openai.azure.com/",
    "api_key": "azure-private-value",
}


class Providers:
    def __init__(self):
        self.links = {}
        self.inference = []

    def auth(self, request):
        assert request.headers["apikey"] == "publishable-fixture"
        data = json.loads(request.content)
        if request.url.path.endswith("/otp"):
            email = data["email"]
            assert email in SUBJECTS
            assert request.url.params["redirect_to"] == ORIGIN + "/api/v1/auth/email/callback"
            self.links[email] = data["code_challenge"]
            return httpx.Response(200, json={})
        assert request.url.params["grant_type"] == "pkce"
        email = data["auth_code"]
        verifier = data["code_verifier"].encode()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).decode().rstrip("=")
        if self.links.get(email) != challenge:
            return httpx.Response(400)
        return httpx.Response(
            200,
            json={
                "access_token": "external-token",
                "user": {"id": str(SUBJECTS[email]), "email": email, "email_confirmed_at": "today"},
            },
        )

    def ai(self, request):
        key = request.headers["authorization"]
        if key == "Bearer invalid" or getattr(self, "revoked_ai", False):
            return httpx.Response(403, text="private upstream error")
        model = json.loads(request.content)["model"]
        self.inference.append((str(request.url), model))
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})


@pytest.fixture
def pilot(store, tmp_path, monkeypatch):  # noqa: F811
    config = replace(
        settings(store.dsn),
        public_origin=ORIGIN,
        allow_local_bearer=False,
        github_app_enabled=False,
        email_auth_url=SUPABASE,
        email_auth_key="publishable-fixture",
        email_allowed=frozenset(SUBJECTS),
    )
    providers = Providers()
    vault = FileVault(tmp_path / "vault", Fernet.generate_key())

    class GitHub:
        def __init__(self, token, **kwargs):
            assert token.startswith("github_pat_")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def verify(self, url, branch):
            if getattr(providers, "revoked_github", False):
                from packages.core import Failure

                raise Failure("access_denied", "The test token was revoked.")
            assert (url, branch) == (REPO.repository_url, REPO.base_branch)
            return REPO

        def request(self, path, *, params):
            assert path == "/repos/example/sandbox/pulls"
            return []

    monkeypatch.setattr("apps.api.main.GitHub", GitHub)
    app = create_app(
        config,
        store=store,
        vault=vault,
        oauth_transport=httpx.MockTransport(providers.auth),
        model_transport=httpx.MockTransport(providers.ai),
    )
    return app, config, providers, vault, store


def sign_in(client, email):
    start = client.post("/api/v1/auth/email/start", json={"email": email})
    assert start.status_code == 204 and not start.content
    result = client.get("/api/v1/auth/email/callback", params={"code": email})
    assert result.headers["location"] == ORIGIN + "/"
    assert "httponly" in result.headers.get("set-cookie").lower()
    identity = client.get("/api/v1/auth/session").json()
    assert identity["email_signin"] and identity["login"] == email
    client.headers["X-CSRF-Token"] = identity["csrf_token"]


def browser(app):
    return TestClient(app, base_url=ORIGIN, follow_redirects=False, headers={"Origin": ORIGIN})


def test_invited_email_login_is_browser_bound_and_single_use(pilot):
    app, _, providers, _, _ = pilot
    with browser(app) as alice, browser(app) as other:
        assert alice.get("/api/v1/auth/mode").json() == {"mode": "email"}
        assert alice.get("/api/v1/auth/github/start").headers["location"].endswith("unconfigured")
        assert alice.get("/api/v1/projects").status_code == 401
        assert (
            alice.post(
                "/api/v1/auth/email/start", json={"email": "not-invited@example.org"}
            ).status_code
            == 204
        )
        assert not providers.links
        assert (
            alice.post(
                "/api/v1/auth/email/start",
                headers={"Origin": "https://other.example"},
                json={"email": ALICE},
            ).status_code
            == 403
        )
        sign_in(alice, ALICE)
        assert (
            other.get("/api/v1/auth/email/callback", params={"code": ALICE})
            .headers["location"]
            .endswith("email_expired")
        )
        assert other.get("/api/v1/projects").status_code == 401
        assert (
            alice.get("/api/v1/auth/email/callback", params={"code": ALICE})
            .headers["location"]
            .endswith("email_expired")
        )
        assert alice.post("/api/v1/auth/logout").status_code == 204
        assert alice.get("/api/v1/projects").status_code == 401


def test_hosted_connection_checks_both_providers_and_keeps_project_secrets_private(pilot):
    app, config, providers, vault, database = pilot
    with browser(app) as alice, browser(app) as bob:
        sign_in(alice, ALICE)
        check(alice, "Session", alice.get("/api/v1/auth/session").json())
        sign_in(bob, BOB)
        base = "/api/v1/projects"
        payload = {
            "name": "Pilot",
            "repository_url": REPO.repository_url,
            "base_branch": REPO.base_branch,
            "github_token": "github_pat_fixture",
            "ai": OPENAI,
        }
        headers = {"Idempotency-Key": str(uuid4())}
        first = alice.post(base + "/hosted", json=payload, headers=headers)
        assert first.status_code == 201, first.text
        project = first.json()
        check(alice, "Project", project)
        assert project["github_access"] == "token" and "staging_url" not in project
        assert alice.post(base + "/hosted", json=payload, headers=headers).json() == project
        path = base + "/" + project["id"]
        assert bob.get(base).json()["items"] == []
        assert bob.get(path + "/ai").status_code == 404
        assert bob.put(path + "/ai", json=AZURE).status_code == 404
        assert alice.post("/api/v1/ai/test", json=AZURE).status_code == 204
        assert (
            alice.post(
                "/api/v1/ai/test", json={**AZURE, "endpoint": "https://example.org"}
            ).status_code
            == 422
        )
        owner = config.email_owner_prefix + str(SUBJECTS[ALICE])
        old_ref = database.project_secret_ref(owner, project["id"])
        failed = alice.put(path + "/ai", json={**AZURE, "api_key": "invalid"})
        assert failed.status_code == 403 and failed.json()["code"] == "ai_access_denied"
        assert database.project_secret_ref(owner, project["id"]) == old_ref
        assert alice.put(path + "/ai", json=AZURE).status_code == 204
        ref = database.project_secret_ref(owner, project["id"])
        assert ref != old_ref and not (vault.root / old_ref).exists()
        assert vault.get(ref)["github_token"] == payload["github_token"]
        assert json.loads(vault.get(ref)["ai_connection"])["api_key"] == AZURE["api_key"]
        config_data = alice.get(path + "/ai").json()
        assert config_data == {k: v for k, v in AZURE.items() if k != "api_key"} | {
            "configured": True
        }
        assert providers.inference == [
            ("https://api.openai.com/v1/chat/completions", OPENAI["model"]),
            ("https://resource.openai.azure.com/openai/v1/chat/completions", AZURE["model"]),
            ("https://resource.openai.azure.com/openai/v1/chat/completions", AZURE["model"]),
        ]
        assert alice.get(path + "/github-token").json() == {"status": "connected"}
        analysis_key = {"Idempotency-Key": str(uuid4())}
        providers.revoked_github = True
        assert alice.post(path + "/jobs", json={"kind": "analysis"}, headers=analysis_key).json()["code"] == "access_denied"
        assert database.queued() == []
        providers.revoked_github = False
        providers.revoked_ai = True
        assert alice.post(path + "/jobs", json={"kind": "analysis"}, headers=analysis_key).json()["code"] == "ai_access_denied"
        assert database.queued() == []
        providers.revoked_ai = False
        analysis = alice.post(path + "/jobs", json={"kind": "analysis"}, headers=analysis_key)
        providers.revoked_ai = True
        assert alice.post(path + "/jobs", json={"kind": "analysis"}, headers=analysis_key).json() == analysis.json()
        providers.revoked_ai = False
        assert analysis.status_code == 202, analysis.text
        def request_generation():
            return alice.post(
                path + "/jobs",
                json={"kind": "generation", "input_type": "test_case", "input_text": "Sign in."},
                headers={"Idempotency-Key": str(uuid4())},
            )

        assert request_generation().json()["code"] == "approval_required"
        job = database.claim(analysis.json()["id"])
        database.update(job, stage="analyse", base_sha="a" * 40)
        findings = RepositoryFindings(
            "Playwright Test / TypeScript",
            ["specs"],
            ["pages/Login.ts: signIn"],
            ["specs/old.spec.ts: skip modifier"],
            "source files: 5",
        )
        database.propose(job, "Reuse signIn.", findings)
        proposal = path + "/frameworks/1"
        assert request_generation().json()["code"] == "approval_required"
        assert bob.get(proposal).status_code == 404
        assert bob.put(proposal + "/approval", json={"rules": "Unowned edit."}).status_code == 404
        assert alice.put(proposal + "/approval", json={"rules": AZURE["api_key"]}).status_code == 422
        approved = alice.put(proposal + "/approval", json={"rules": "Reuse signIn in specs."}).json()
        check(alice, "Framework", approved)
        assert approved["source_sha"] == "a" * 40
        assert approved["findings"] == asdict(findings)
        assert approved["approved_rules"] == "Reuse signIn in specs."
        assert approved["proposed_rules"] == "Reuse signIn."
        assert request_generation().json()["code"] == "generation_unavailable"

        second = alice.post(
            path + "/jobs", json={"kind": "analysis"}, headers={"Idempotency-Key": str(uuid4())}
        )
        job = database.claim(second.json()["id"])
        database.update(job, stage="analyse", base_sha="b" * 40)
        database.propose(job, "Reuse signIn and resetSession.", replace(findings, conflicts=[]))
        current = alice.get(path).json()
        assert current["active_version"] == 1 and current["latest_version"] == 2
        assert alice.get(proposal).json() == approved
        assert alice.get(path + "/frameworks/2").json()["source_sha"] == "b" * 40
        assert len(alice.get(path + "/jobs").json()["items"]) == 2


def test_email_mode_rejects_no_login_configuration():
    with pytest.raises(ValueError, match="disable local demo"):
        replace(
            settings("test"),
            local_demo=True,
            email_auth_url=SUPABASE,
            email_auth_key="key",
            email_allowed=frozenset(SUBJECTS),
        )


def test_local_email_demo_requires_explicit_loopback_configuration():
    local = {
        "email_auth_url": "http://pilot-auth:9999",
        "email_auth_key": "local-demo",
        "email_allowed": frozenset({"demo@example.test"}),
        "allow_local_bearer": False,
        "github_app_enabled": False,
    }
    base = settings("test")
    assert replace(base, **local, email_auth_local=True).email_enabled
    with pytest.raises(ValueError):
        replace(base, **local)
    with pytest.raises(ValueError, match="requires loopback"):
        replace(base, **local, email_auth_local=True, public_origin=ORIGIN)
    with pytest.raises(ValueError, match="pilot-auth"):
        replace(base, **{**local, "email_auth_url": "http://other:9999"}, email_auth_local=True)


@pytest.mark.parametrize("outcome", [
    "pass", "missing", "conflict", "combined", "assertion",
    pytest.param("live", marks=pytest.mark.skipif(not os.getenv("CHECK_DOCKER"), reason="requires Docker")),
])
def test_hosted_batch_verifies_and_never_publishes(pilot, outcome, monkeypatch, tmp_path):
    from contextlib import contextmanager

    from apps.worker.flow import process
    from packages.core import Evidence, Patch, Report, Snapshot
    from packages.generation import parse_cases
    from packages.hermes import Hermes
    from packages.verification import Runner as PlaywrightRunner
    from packages.verification import validate

    monkeypatch.setenv("DAILY_JOB_UNITS", "100")
    live = outcome == "live"
    if live:
        runner_login_site(monkeypatch)
        fixture_snapshot = make_repo(tmp_path / "source", brownfield=True)
    app, config, _, vault, database = pilot
    with browser(app) as alice, browser(app) as bob:
        sign_in(alice, ALICE)
        sign_in(bob, BOB)

        def post(path, payload, key=None):
            return alice.post(path, json=payload, headers={"Idempotency-Key": key or str(uuid4())})

        project = post("/api/v1/projects/hosted", {
            "name": "Verify uploaded cases", "repository_url": REPO.repository_url,
            "base_branch": REPO.base_branch, "github_token": "github_pat_fixture", "ai": OPENAI,
        })
        assert project.status_code == 201, project.text
        project_id = project.json()["id"]
        path = f"/api/v1/projects/{project_id}"
        batches = path + "/batches"
        feature = "Feature: Login\n  Scenario: Sign in\n    Given I sign in\n    Then I see Dashboard"
        payload = {
            "framework_version": 1,
            "staging_url": "https://staging.example.org/",
            "credentials": {"username": "test-user", "password": "staging_private_value"},
            "files": [{"name": "login.feature", "text": feature},
                      {"name": "logout.txt", "text": "Sign out. Expect Login."}],
        }
        if live:
            payload["credentials"] = {"username": USERNAME, "password": PASSWORD}
            payload["files"][1] = {
                "name": "dashboard.txt", "text": "Sign in. Expect the Dashboard heading to be visible.",
            }
        assert post(batches, payload).json()["code"] == "approval_required"

        def approve(version):
            job = database.claim(post(path + "/jobs", {"kind": "analysis"}).json()["id"])
            database.update(job, stage="analyse", base_sha="a" * 40)
            database.propose(job, f"Rules {version}")
            response = alice.put(path + f"/frameworks/{version}/approval", json={"rules": f"Rules {version}"})
            assert response.status_code == 200, response.text

        approve(1)
        if outcome == "pass":
            additions = [
                ({"files": [
                    payload["files"][0], {**payload["files"][0], "name": "LOGIN.FEATURE"},
                ]}, "invalid_batch"),
                ({"files": [{"name": "wrong.csv", "text": feature}]}, "invalid_batch"),
                ({"files": [{"name": "empty.txt", "text": " \t"}]}, "invalid_batch"),
                ({"files": [{"name": "large.txt", "text": "界" * 70_000}]}, "invalid_batch"),
                ({"staging_url": "https://unapproved.example.org/"}, "invalid_staging"),
                ({"files": [{"name": "case.txt", "text": "Secret: staging_private_value"}]}, "batch_secrets"),
            ]
            for change, code in additions:
                assert post(batches, {**payload, **change}).json()["code"] == code

        key = str(uuid4())
        response = post(batches, payload, key)
        assert response.status_code == 202, response.text
        batch = response.json()
        check(alice, "Batch", batch)
        assert batch["status"] == "queued"
        assert post(batches, payload, key).json() == batch
        assert post(batches, {**payload, "staging_url": "https://staging.example.org/login"}, key).json()["code"] == "key_conflict"
        batch_path = batches + "/" + batch["id"]
        assert bob.get(batch_path).status_code == 404
        assert bob.get(batch_path + "/artifact").status_code == 404
        assert alice.get(batch_path + "/artifact").status_code == 409

        approve(2)
        assert post(batches, payload).json()["code"] == "stale_version"
        if outcome == "pass":
            abandoned = database.claim(batch["id"])
            database.update(abandoned, stage="verify", base_sha="b" * 40)
            with database.connect() as conn:
                conn.execute(
                    "UPDATE jobs SET lease_until=now() - interval '1 second' WHERE id=%s",
                    (batch["id"],),
                )
            assert batch["id"] in database.queued()

        class Repository:
            def checkout(self, repo, root, sha):
                assert repo == REPO and sha == ("b" * 40 if outcome == "pass" else None)
                if live:
                    copytree(fixture_snapshot, root, dirs_exist_ok=True, ignore=ignore_patterns(".git"))
                return Snapshot(root, "b" * 40)
            # Deliberately no publish or recover methods.

        class Agent:
            def retrieve(self, snapshot, rules, scenario):
                assert rules == "Rules 1"
                return ""

            def inspect(self, scenario, candidates):
                outcomes = (
                    parse_cases(scenario, Hermes({}))[0]["outcomes"]
                    if scenario.input_type == "feature" or live else ["Login"]
                )
                return Evidence([], ["getByRole('heading', { name: 'Dashboard' })"], outcomes)

            def generate(self, snapshot, rules, scenario, candidates, evidence, prior, diagnostics):
                index = 1 if scenario.input_type == "feature" else 2
                title = f"test for file {index}"
                path = f"tests/{1 if outcome == 'conflict' else index}.spec.ts"
                code = f"test('{title}', async () => {{ await expect(page.getByRole('heading')).toBeVisible() }});"
                if live:
                    marker = evidence.coverage[evidence.outcomes[0]]
                    code = """import { test, expect } from '@playwright/test';
import { LoginPage } from '../pages/LoginPage';
""" + f"""test('{title}', async ({{ page }}) => {{
    await new LoginPage(page).signIn(process.env.TEST_USERNAME!, process.env.TEST_PASSWORD!);
    await expect(page.getByRole('heading', {{ name: 'Dashboard', exact: true }}), '{marker}').toBeVisible();
}});
"""
                return Patch(
                    {path: code},
                    [], [path],
                    {} if index == 2 and outcome == "missing" else {evidence.outcomes[0]: title},
                )

        calls = []

        class Runner:
            def verify(self, snapshot, patch, evidence):
                validate(snapshot, patch, evidence)
                calls.append(len(patch.tests))
                if live:
                    return PlaywrightRunner({"staging_url": "http://127.0.0.1:8181"}, payload["credentials"]).verify(
                        snapshot, patch, evidence,
                    )
                if outcome == "combined" and len(patch.tests) == 2:
                    return Report("fail", patch.digest(), "Integration checks failed.")
                if outcome == "assertion" and "test for file 2" in patch.mapping.values():
                    return Report("draft", patch.digest(), "Assertion failed twice.",
                                  executed=len(patch.tests), failed_titles=("test for file 2",))
                return Report("pass", patch.digest(), "Passed.", executed=len(patch.tests))

        @contextmanager
        def deps(project):
            saved = vault.get(project["batch_staging_ref"])
            assert saved == {"staging_url": payload["staging_url"], **payload["credentials"]}
            yield Repository(), Agent(), Runner(), (saved["password"],)

        process(batch["id"], database, deps)
        final = alice.get(batch_path).json()
        check(alice, "Batch", final)
        assert final["framework_version"] == 1 and final["base_sha"] == "b" * 40
        assert [item["name"] for item in final["results"]] == [item["name"] for item in payload["files"]]
        assert final["results"][0]["status"] == "passed", final
        assert alice.get(batches).json()["items"] == [final]
        assert all(item["kind"] == "analysis" for item in alice.get(path + "/jobs").json()["items"])
        artifact_response = alice.get(batch_path + "/artifact")
        if outcome in ("pass", "assertion", "live"):
            assert calls == [1, 1, 2]
            assert final["status"] == "ready_for_review"
            assert final["test_result"] == ("failed" if outcome == "assertion" else "passed")
            assert final["results"][1]["status"] == (
                "reproducible_failure" if outcome == "assertion" else "passed"
            )
            artifact = artifact_response.json()
            check(alice, "BatchArtifact", artifact)
            digest = artifact.pop("digest")
            assert artifact["results"] == final["results"]
            assert digest == final["digest"] == hashlib.sha256(
                json.dumps(artifact, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            process(batch["id"], database, deps)
            assert alice.get(batch_path + "/artifact").json() == {**artifact, "digest": digest}
        else:
            assert final["status"] == "blocked" and "digest" not in final
            assert artifact_response.status_code == 409
            assert post(batch_path + "/publish", {"digest": "a" * 64}).json()["code"] == "batch_not_ready"
            if outcome == "missing":
                assert final["results"][1]["status"] == "blocked"
                assert "Map every expected outcome" in final["results"][1]["summary"]
            elif outcome == "conflict":
                assert "both changed tests/1.spec.ts differently" in final["summary"]
            else:
                assert "Integration checks failed" in final["summary"]
        assert payload["credentials"]["password"] not in json.dumps(final)
        assert payload["credentials"]["password"] not in artifact_response.text


@pytest.mark.parametrize("case", ["success", "stale", "revoked", "write_denied", "moving", "legacy"])
def test_reviewed_draft_publication(pilot, case, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from apps.worker.flow import process
    from apps.worker.main import dependencies
    from packages.core import review_digest
    from packages.github import GitHub
    from packages.github.test_github import COMMIT, ROOT, SOURCE
    from packages.github.test_github import REPO as PUBLISH_REPO
    from tests.acceptance.test_pipeline import FixtureRemote

    class ReviewRemote(FixtureRemote):
        base = SOURCE
        revoked = False
        deny_ref = False
        move_on_commit = False

        def __call__(self, request):
            path = request.url.path
            if request.url.host == "api.github.com" and self.revoked:
                return httpx.Response(403)
            if path == ROOT + "/branches/main":
                return httpx.Response(200, json={"commit": {"sha": self.base}})
            if path == ROOT + "/git/trees/" + "b" * 40:
                return httpx.Response(200, json={"tree": [
                    {"path": "tests", "mode": "040000", "type": "tree", "sha": "f" * 40},
                ]})
            if path == ROOT + "/git/trees/" + "f" * 40:
                return httpx.Response(200, json={"tree": [
                    {"path": "sign-in.spec.ts", "mode": "100644", "type": "blob", "sha": "a" * 40,
                     "size": len(original)},
                ]})
            if path == ROOT + "/git/blobs/" + "a" * 40:
                return httpx.Response(200, json={
                    "encoding": "base64", "content": base64.b64encode(original).decode(),
                })
            if path == ROOT + "/pulls" and request.url.params.get("state") == "open":
                return httpx.Response(200, json=[])
            if self.deny_ref and path == ROOT + "/git/refs" and request.method == "POST":
                return httpx.Response(403)
            response = super().__call__(request)
            if self.move_on_commit and path == ROOT + "/git/commits":
                self.base = "e" * 40
            return response

    repository = make_repo(tmp_path / "repository", brownfield=True)
    spec = "tests/sign-in.spec.ts"
    original = (repository / spec).read_bytes()
    remote = ReviewRemote(repository)
    app, config, _, vault, database = pilot
    owner = config.email_owner_prefix + str(SUBJECTS[ALICE])
    project_id, _ = database.create_project(
        owner, uuid4(), b"p" * 32,
        {
            "name": "Publication fixture", "provider": "playwright", "language": "typescript",
            "github_access": "token", "mcp_config": {"profile": "managed-playwright"},
        },
        PUBLISH_REPO, vault.put({"github_token": "synthetic", "ai_connection": json.dumps(OPENAI)}),
    )
    analysis = database.submit(owner, project_id, uuid4(), b"a" * 32, {"kind": "analysis"})
    job = database.claim(analysis["id"])
    database.update(job, stage="analyse", base_sha=SOURCE)
    database.propose(job, "Use the shared page object.")
    database.approve(owner, project_id, 1, "Use the shared page object.")
    batch, _ = database.submit_batch(
        owner, project_id, uuid4(), b"b" * 32, [{"name": "login.feature", "text": "A test."}],
        vault.put({"staging_url": "https://staging.example.org"}), 1,
    )
    job = database.claim(batch["id"])
    database.update(job, stage="verify", base_sha=SOURCE)
    patch = {spec: "import { test } from '@playwright/test';\ntest('reviewed test', () => {});\n"}
    artifact = {
        "base_sha": SOURCE, "framework_version": 1, "files": patch, "tests": [spec], "coverage_version": 1,
        "reused": [], "results": [{
            "name": "login.feature", "status": "passed", "mapping": {"Dashboard": "reviewed test"},
        }], "summary": "Passed.", "test_result": "passed",
    }
    if case == "legacy":
        artifact.pop("coverage_version")
    reviewed = review_digest(artifact)
    database.finish_batch(job, artifact["results"], "Passed.", artifact, reviewed)
    remote.branch = f"automation/{batch['id']}"

    def client(token):
        return GitHub(token, transport=httpx.MockTransport(remote))

    monkeypatch.setattr("apps.api.main.GitHub", client)
    monkeypatch.setattr("apps.worker.main.GitHub", client)
    monkeypatch.setattr("apps.worker.main.FileVault", lambda: vault)
    monkeypatch.setenv("EMAIL_AUTH_URL", SUPABASE)
    path = f"/api/v1/projects/{project_id}/batches/{batch['id']}"
    with browser(app) as alice, browser(app) as bob:
        sign_in(alice, ALICE)
        sign_in(bob, BOB)

        def publish(key=None, *, api=alice, digest=reviewed, retry_of=None):
            body = {"digest": digest} | ({"retry_of": retry_of} if retry_of else {})
            return api.post(path + "/publish", json=body,
                            headers={"Idempotency-Key": str(key or uuid4())})

        denied = publish(api=bob)
        assert denied.status_code == 404
        assert bob.get(path + "/review").status_code == 404
        comparison = alice.get(path + "/review")
        assert comparison.status_code == 200, comparison.text
        review = comparison.json()
        check(alice, "BatchReview", review)
        assert review["digest"] == reviewed and review["current_base_sha"] == SOURCE
        assert "login form is available" in review["files"][0]["before"]
        assert review["files"][0]["after"] == patch[spec]
        assert publish(digest="1" * 64).json()["code"] == "review_mismatch"
        assert database.queued() == [] and not remote.writes
        if case == "legacy":
            assert alice.get(path).json()["reverify_required"] is True
            assert publish().json()["code"] == "reverify_required"
            assert not database.queued() and not remote.writes
            return

        first_key, second_key = uuid4(), uuid4()
        with ThreadPoolExecutor(2) as pool:
            responds = list(pool.map(publish, (first_key, second_key)))
        assert all(reply.status_code == 202 for reply in responds), [reply.text for reply in responds]
        assert all(reply.json()["publication"]["status"] == "queued" for reply in responds)
        publication_id, = database.queued()
        assert not remote.writes
        if case == "stale":
            remote.base = "e" * 40
        elif case == "revoked":
            remote.revoked = True
        elif case == "write_denied":
            remote.deny_ref = True
        elif case == "moving":
            remote.move_on_commit = True
        process(publication_id, database, dependencies)
        result = alice.get(path).json()
        check(alice, "Batch", result)
        if case in {"stale", "moving"}:
            assert result["publication"]["error_code"] == "stale_base", result
            assert remote.pr is None
            assert remote.writes == ([] if case == "stale" else [ROOT + "/git/trees", ROOT + "/git/commits"])
            assert publish().status_code == 409
            assert alice.get(path + "/base-status").json()["current_base_sha"] != SOURCE
            return
        original = result
        if case in {"revoked", "write_denied"}:
            assert result["publication"]["error_code"] == "access_denied", result
            assert not remote.pr
            assert publish(first_key).json() == publish(second_key).json() == result
            assert publish().json() == result
            assert not database.queued()
            remote.revoked = remote.deny_ref = False
            with ThreadPoolExecutor(2) as pool:
                retries = list(pool.map(
                    lambda key: publish(key, retry_of=result["publication"]["id"]).json(),
                    (uuid4(), uuid4()),
                ))
            assert retries[0] == retries[1] and retries[0]["publication"]["status"] == "queued"
            retry, = database.queued()
            process(retry, database, dependencies)
            result = alice.get(path).json()
        assert result["publication"] == {
            "id": result["publication"]["id"], "status": "published",
            "pr_url": PUBLISH_REPO.repository_url + "/pull/7",
        }, result
        assert remote.remote == COMMIT and remote.pr["draft"]
        assert remote.files == patch
        assert remote.writes == [ROOT + suffix for suffix in ("/git/trees", "/git/commits", "/git/refs", "/pulls")]
        assert f"automation-job:{batch['id']}" in remote.pr["body"]
        assert publish().json() == result
        assert publish(first_key).json() == publish(second_key).json() == original
        assert not database.queued()
        remote.base = "e" * 40
        assert alice.get(path + "/base-status").json() == {
            "base_sha": SOURCE, "current_base_sha": "e" * 40,
        }
