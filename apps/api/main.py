"""AutomationAgentic HTTP API. All records are scoped to the verified application owner."""

import logging
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import psycopg
import yaml
from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi import Path as RouteParam
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from packages.core import Failure, Repo, Vault
from packages.core.demo import DemoRepository
from packages.core.profiles import approved_staging, profiles
from packages.github import GitHub
from packages.github.token import verify_pr_access, verify_token
from packages.runtime.model import ModelConnection
from packages.store import Store

from .auth import BrowserAuth
from .github import InstallationFlow
from .inputs import (
    SECRET,
    Analysis,
    Approval,
    BatchRequest,
    Credentials,
    Generation,
    GitHubToken,
    HostedProject,
    Installation,
    Project,
    PublishBatch,
)
from .model_connection import check_model
from .review import MAX_SOURCE_BYTES, review_files
from .security import Settings

log = logging.getLogger(__name__)
Key = Annotated[UUID, Header(alias="Idempotency-Key")]
Version = Annotated[int, RouteParam(ge=1)]
GitHubId = Annotated[int, RouteParam(gt=0, le=2**53 - 1)]
Page = Annotated[int, Query(gt=0)]
Cursor = Annotated[str | None, Query(min_length=1, max_length=1024)]
ERRORS = {
    "unauthenticated": (401, "Sign in to your workspace."),
    "ai_access_denied": (403, "Check the AI API key and permissions."),
    "ai_configuration": (422, "Check the AI model or deployment name and resource endpoint."),
    "ai_unavailable": (503, "The AI provider did not respond successfully. Try again."),
    "generation_unavailable": (409, "Use Upload and verify to generate tests for a hosted project."),
    "batch_not_ready": (409, "This batch does not have a verified artifact."),
    "review_mismatch": (409, "Reload the review before creating a draft PR."),
    "retry_unavailable": (409, "Reload the batch and select a failed publication to retry."),
    "reverify_required": (409, "Verify a new batch under the current assertion checks before publishing."),
    "stale_base": (409, "The base branch moved. Verify a new batch before creating a draft PR."),
    "review_unavailable": (422, "The source files cannot be safely displayed for review."),
    "invalid_batch": (422, "Use 1–5 unique, non-empty UTF-8 .feature or .txt files, at most 200 KB total. Enter both test account fields or leave both blank."),
    "batch_secrets": (422, "Remove credentials from the uploaded files and use the test account fields."),
    "invalid_staging": (422, "Use an approved HTTPS staging URL without credentials or query parameters."),
    "csrf_invalid": (403, "Refresh the page and retry."),
    "access_denied": (403, "Reconnect GitHub and check the selected repository permissions."),
    "github_unavailable": (503, "GitHub App connections are not configured."),
    "connection_conflict": (409, "Wait for active jobs to finish, refresh the project and retry."),
    "not_found": (404, "Record not found."),
    "project_exists": (409, "This repository and branch are already connected."),
    "approval_required": (409, "Approve the project framework first."),
    "stale_version": (409, "Reload the latest proposal before approving."),
    "analysis_active": (409, "Analysis already in progress."),
    "key_conflict": (409, "Use a new idempotency key for changed data."),
    "invalid_input": (422, "Check the supplied fields, staging host and repository details."),
    "unsupported_stack": (422, "Select Playwright and TypeScript."),
    "invalid_mcp": (422, "Choose a supported MCP profile."),
    "missing_base_commit": (422, "Create an initial commit before connecting this repository."),
    "rate_limited": (429, "Too many requests. Try again later."),
    "unavailable": (503, "A dependency is unavailable. Try again later."),
    "internal_error": (500, "The request could not be completed."),
}


def _error(request: Request, code: str):
    if code == "repo_changed":
        code = "invalid_input"
    if code not in ERRORS:
        code = "internal_error"
    status, message = ERRORS[code]
    if code in {"csrf_invalid", "access_denied", "rate_limited", "connection_conflict"}:
        log.warning("Request %s blocked: %s", request.state.request_id, code)
    if code in {"ai_access_denied", "ai_configuration", "ai_unavailable"}:
        log.warning("AI connection check failed: code=%s request=%s", code, request.state.request_id)
    if code == "access_denied" and request.scope["path"].endswith(
        ("/github-token", "/projects/hosted")
    ):
        message = (
            "Check token expiry and repository selection. Grant Contents and Pull requests "
            "read and write access, then save again."
        )
    if code == "access_denied" and request.scope["path"] == "/api/v1/github/webhook":
        message = "Invalid webhook signature."
    return JSONResponse(
        {"code": code, "message": message, "request_id": request.state.request_id},
        status_code=status,
    )


def _public(row):
    return jsonable_encoder(row, exclude_none=True)


def _digest(settings, body):
    return settings.digest(body.model_dump(exclude_unset=True))


def _public_batch(row):
    if not row.pop("current_coverage", False) and row["status"] == "succeeded":
        row["reverify_required"] = True
    if row["status"] == "succeeded":
        row["status"] = "ready_for_review"
    elif row["status"] in {"blocked", "failed"}:
        row["status"] = "blocked"
        row["results"] = [
            {**result, "status": "not_verified"}
            if result["status"] in {"pending", "running"} else result
            for result in row["results"]
        ]
    return row


def create_app(
    settings: Settings | None = None,
    *,
    vault: Vault | None = None,
    github_app=None,
    store: Store | None = None,
    oauth_transport=None,
    model_transport=None,
):
    settings = settings or Settings.from_env()
    store = store or Store(settings.database_url)

    @lru_cache
    def github():
        if settings.local_demo:
            return DemoRepository()
        if not settings.github_app_enabled:
            raise Failure("github_unavailable", "GitHub App connections are disabled.")
        if github_app is not None:
            return github_app
        from packages.github.app import GitHubApp

        return GitHubApp(store)

    app = FastAPI(title="AutomationAgentic", redirect_slashes=False)

    @lru_cache
    def contract():
        spec = Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml"
        return yaml.safe_load(spec.read_text())

    app.openapi = contract

    @lru_cache
    def secrets():
        if vault is not None:
            return vault
        from packages.runtime.vault import FileVault

        return FileVault()

    def discard(ref):
        try:
            secrets().delete(ref)
        except (OSError, Failure):
            # A committed replacement must not be reported as a failed rotation.
            log.error("Vault cleanup failed; inspect orphan entries.")

    @app.middleware("http")
    async def request_context(request, call_next):
        request.state.request_id = str(uuid4())
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 - last HTTP boundary must not expose internals.
            # Never log validation payloads, credentials, database SQL details or external errors.
            log.error("Request %s failed: %s", request.state.request_id, type(exc).__name__)
            response = _error(request, "internal_error")
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Request-Id"] = request.state.request_id
        return response

    @app.exception_handler(Failure)
    async def domain_error(request, exc):
        return _error(request, exc.code)

    @app.exception_handler(psycopg.OperationalError)
    @app.exception_handler(OSError)
    async def unavailable(request, exc):
        return _error(request, "unavailable")

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        invalid_mcp = any("mcp_config" in item["loc"] for item in exc.errors())
        return _error(request, "invalid_mcp" if invalid_mcp else "invalid_input")

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return _error(request, "not_found" if exc.status_code == 404 else "invalid_input")

    auth = BrowserAuth(settings, store, oauth_transport)
    Owner = Annotated[str, Depends(auth.owner)]
    router = APIRouter(prefix="/api/v1")
    auth.register(router)
    flow = InstallationFlow(auth, github)
    router.post("/github/install")(flow.install)
    router.get("/github/setup")(flow.setup)
    router.post("/github/webhook", status_code=204)(flow.webhook)

    @router.get("/github/installations")
    def installations(user: Owner, page: Page = 1):
        return github().installations(user, page)

    @router.get("/github/installations/{installation_id}/repositories")
    def repositories(user: Owner, installation_id: GitHubId, page: Page = 1):
        return github().repositories(user, installation_id, page)

    @router.get("/github/installations/{installation_id}/repositories/{github_repo_id}/branches")
    def branches(user: Owner, installation_id: GitHubId, github_repo_id: GitHubId, page: Page = 1):
        return github().branches(user, installation_id, github_repo_id, page)

    def page(user, collection, rows):
        result = {"items": _public(rows[:25])}
        if len(rows) > 25:
            result["next_cursor"] = settings.cursor(user, collection, rows[24])
        return result

    @app.get("/healthz", include_in_schema=False)
    def health():
        if (
            not settings.database_url
            or not settings.hmac_key
            or (settings.bearer_enabled and not settings.jwt_secret)
        ):
            raise Failure("unavailable", "Configure the application.")
        with store.connect() as conn:
            conn.execute("SELECT id FROM projects LIMIT 0")
        return {"status": "ok"}

    @router.get("/capabilities")
    def capabilities(user: Owner):
        return {
            "stacks": [{"provider": "playwright", "language": "typescript", "profiles": profiles()}]
        }

    @router.get("/projects")
    def list_projects(user: Owner, cursor: Cursor = None):
        position = settings.position(user, "projects", cursor)
        return page(user, "projects", store.projects(user, position))

    @router.post("/projects", status_code=201)
    def create_project(body: Project, user: Owner, key: Key):
        digest = _digest(settings, body)
        replay = store.project_replay(user, key, digest)
        if replay:
            return _public(store.project(user, replay))
        body.check(settings.staging_hosts)
        repo = github().verify(user, body.installation_id, body.github_repo_id, body.base_branch)
        if repo.github_repo_id != body.github_repo_id:
            raise Failure("access_denied", "Repository identity changed.")
        return save_project(
            user,
            key,
            digest,
            body.model_dump(exclude={"credentials"}),
            repo,
            body.credentials.model_dump(exclude_none=True),
        )

    def save_project(user, key, digest, data, repo, credentials):
        ref = secrets().put(credentials)
        try:
            project_id, created = store.create_project(user, key, digest, data, repo, ref)
        except psycopg.OperationalError:
            # Lost COMMIT reply: don't delete a possibly live entry.
            raise
        except Exception:
            discard(ref)
            raise
        if not created:
            discard(ref)
        return _public(store.project(user, project_id))

    def require_email_mode():
        if not settings.email_enabled:
            raise Failure("not_found", "Hosted project settings are disabled.")

    def require_fine_grained(token):
        if not token.startswith("github_pat_"):
            raise Failure("access_denied", "Use a fine-grained token for the selected repository.")

    @router.post("/ai/test", status_code=204)
    def test_model(body: ModelConnection, user: Owner):
        require_email_mode()
        check_model(body, model_transport)

    @router.post("/projects/hosted", status_code=201)
    def create_hosted_project(body: HostedProject, user: Owner, key: Key):
        require_email_mode()
        digest = _digest(settings, body)
        replay = store.project_replay(user, key, digest)
        if replay:
            return _public(store.project(user, replay))
        require_fine_grained(body.github_token)
        with GitHub(body.github_token) as gh:
            repo = gh.verify(body.repository_url, body.base_branch)
            verify_pr_access(gh, repo)
        check_model(body.ai, model_transport)
        return save_project(
            user,
            key,
            digest,
            {
                "name": body.name,
                "provider": "playwright",
                "language": "typescript",
                "mcp_config": {"profile": "managed-playwright", "browser": "chromium"},
                "github_access": "token",
            },
            repo,
            {"github_token": body.github_token, "ai_connection": body.ai.model_dump_json()},
        )

    @router.get("/projects/{project_id}/ai")
    def ai_settings(project_id: UUID, user: Owner):
        require_email_mode()
        ref = store.project_secret_ref(user, project_id)
        saved = secrets().get(ref).get("ai_connection")
        if not saved:
            return {"configured": False}
        model = ModelConnection.model_validate_json(saved)
        return {"configured": True, **model.model_dump(exclude={"api_key"}, exclude_none=True)}

    @router.put("/projects/{project_id}/ai", status_code=204)
    def save_ai_settings(project_id: UUID, body: ModelConnection, user: Owner):
        require_email_mode()
        project = store.project(user, project_id)
        old = store.project_secret_ref(user, project_id)
        check_model(body, model_transport)
        values = secrets().get(old)
        values["ai_connection"] = body.model_dump_json()
        replace_secrets(user, project_id, project_repo(project), old, values)

    def project_repo(project):
        return Repo(project["github_repo_id"], project["repository_url"], project["base_branch"])

    def token_project(user, project_id, *, hosted_only=False):
        if not (settings.email_enabled or (settings.local_demo and not hosted_only)):
            raise Failure("not_found", "Repository token connections are disabled.")
        project = store.project(user, project_id)
        if settings.email_enabled and project.get("github_access") != "token":
            raise Failure("not_found", "Not a token-connected project.")
        return project

    @router.get("/projects/{project_id}")
    def get_project(project_id: UUID, user: Owner):
        return _public(store.project(user, project_id))

    def replace_secrets(user, project_id, repo, previous, values, installation_id=None):
        ref = secrets().put(values)
        try:
            if installation_id is not None:
                old_ref = store.reconnect(user, project_id, installation_id, repo, ref, previous)
            else:
                old_ref = store.rotate(user, project_id, repo, ref, previous)
        except psycopg.OperationalError:
            # Lost commit acknowledgement: the new reference may already be live.
            raise
        except Exception:
            discard(ref)
            raise
        discard(old_ref)

    @router.put("/projects/{project_id}/installation")
    def reconnect(project_id: UUID, body: Installation, user: Owner):
        project = store.project(user, project_id)
        previous = store.project_secret_ref(user, project_id)
        repo = github().verify(
            user, body.installation_id, project["github_repo_id"], project["base_branch"]
        )
        # Copy staging data, never a legacy personal token, into the replacement entry.
        values = secrets().get(previous)
        staging = {key: values[key] for key in Credentials.model_fields if key in values}
        replace_secrets(user, project_id, repo, previous, staging, body.installation_id)
        log.info("Project %s reconnected to GitHub.", project_id)
        return _public(store.project(user, project_id))

    @router.put("/projects/{project_id}/github-token", status_code=204)
    def save_github_token(project_id: UUID, body: GitHubToken, user: Owner):
        project = token_project(user, project_id)
        previous = store.project_secret_ref(user, project_id)
        if settings.email_enabled:
            require_fine_grained(body.github_token)
        with GitHub(body.github_token) as gh:
            repo = verify_token(gh, project)
        values = secrets().get(previous)
        values["github_token"] = body.github_token
        replace_secrets(user, project_id, repo, previous, values)

    @router.get("/projects/{project_id}/github-token")
    def github_token_status(project_id: UUID, user: Owner):
        project = token_project(user, project_id)
        token = secrets().get(store.project_secret_ref(user, project_id)).get("github_token")
        if not token:
            return {"status": "not_connected"}
        try:
            with GitHub(token) as gh:
                verify_token(gh, project)
        except Failure as exc:
            if exc.code in {"access_denied", "repo_changed", "missing_base_commit"}:
                return {"status": "reconnect_required"}
            raise
        return {"status": "connected"}

    @router.put("/projects/{project_id}/credentials", status_code=204)
    def replace_credentials(project_id: UUID, body: Credentials, user: Owner):
        project = store.project(user, project_id)
        if not project["github_connected"]:
            raise Failure("access_denied", "Reconnect the GitHub App first.")
        previous = store.project_secret_ref(user, project_id)
        values = body.model_dump(exclude_none=True)
        if settings.local_demo or settings.email_enabled:
            repo = project_repo(project)
            saved = secrets().get(previous)
            values.update(
                {key: saved[key] for key in ("github_token", "ai_connection") if key in saved}
            )
        else:
            repo = github().verify(
                user, project["installation_id"], project["github_repo_id"], project["base_branch"]
            )
        replace_secrets(user, project_id, repo, previous, values)

    @router.get("/projects/{project_id}/frameworks/{version}")
    def framework(project_id: UUID, version: Version, user: Owner):
        return _public(store.framework(user, project_id, version))

    @router.put("/projects/{project_id}/frameworks/{version}/approval")
    def approve(project_id: UUID, version: Version, body: Approval, user: Owner):
        if SECRET.search(body.rules):
            raise Failure("invalid_input", "Remove secrets before approval.")
        if settings.email_enabled:
            saved = secrets().get(store.project_secret_ref(user, project_id))
            model = saved.get("ai_connection")
            if model and ModelConnection.model_validate_json(model).api_key in body.rules:
                raise Failure("invalid_input", "Remove secrets before approval.")
        return _public(store.approve(user, project_id, version, body.rules))

    @router.get("/projects/{project_id}/jobs")
    def list_jobs(project_id: UUID, user: Owner, cursor: Cursor = None):
        collection = f"jobs/{project_id}"
        position = settings.position(user, collection, cursor)
        return page(user, collection, store.jobs(user, project_id, position))

    @router.post("/projects/{project_id}/jobs", status_code=202)
    def submit(project_id: UUID, body: Analysis | Generation, user: Owner, key: Key):
        digest = _digest(settings, body)
        checked_ref = None
        if settings.email_enabled and isinstance(body, Analysis):
            replay, project = store.prepare_analysis(user, project_id, key, digest)
            if replay:
                return _public(replay)
            checked_ref = project["secret_ref"]
            saved = secrets().get(checked_ref)
            token, model = saved.get("github_token"), saved.get("ai_connection")
            if not token:
                raise Failure("access_denied", "Reconnect GitHub before analyzing.")
            if not model:
                raise Failure("ai_configuration", "Connect a project AI provider before analyzing.")
            with GitHub(token, timeout=5) as gh:
                verify_token(gh, project)
            check_model(ModelConnection.model_validate_json(model), model_transport)
        if settings.email_enabled and isinstance(body, Generation):
            if not store.project(user, project_id)["active_version"]:
                raise Failure("approval_required", "Approve the project framework first.")
            raise Failure("generation_unavailable", "Hosted projects use review-only batches.")
        if isinstance(body, Generation) and SECRET.search(body.input_text):
            raise Failure("invalid_input", "Remove secrets before submitting the case.")
        return _public(
            store.submit(user, project_id, key, digest, body.model_dump(), checked_ref=checked_ref)
        )

    @router.get("/projects/{project_id}/jobs/{job_id}")
    def get_job(project_id: UUID, job_id: UUID, user: Owner):
        return _public(store.job(user, project_id, job_id))

    @router.get("/projects/{project_id}/batches")
    def list_batches(project_id: UUID, user: Owner, cursor: Cursor = None):
        token_project(user, project_id, hosted_only=True)
        collection = f"batches/{project_id}"
        position = settings.position(user, collection, cursor)
        return page(user, collection, [_public_batch(row) for row in store.batches(user, project_id, position)])

    @router.get("/projects/{project_id}/batches/{batch_id}")
    def get_batch(project_id: UUID, batch_id: UUID, user: Owner):
        token_project(user, project_id, hosted_only=True)
        return _public(_public_batch(store.batch(user, project_id, batch_id)))

    @router.get("/projects/{project_id}/batches/{batch_id}/artifact")
    def get_batch_artifact(project_id: UUID, batch_id: UUID, user: Owner):
        token_project(user, project_id, hosted_only=True)
        return _public(store.batch_artifact(user, project_id, batch_id))

    @contextmanager
    def review_repository(user, project_id):
        project = token_project(user, project_id, hosted_only=True)
        saved = secrets().get(store.project_secret_ref(user, project_id))
        token = saved.get("github_token")
        if not token:
            raise Failure("access_denied", "Reconnect the GitHub repository.")
        with GitHub(token) as gh:
            repo = verify_token(gh, project)
            model = saved.get("ai_connection")
            known_secrets = (token, ModelConnection.model_validate_json(model).api_key if model else "")
            yield gh, repo, known_secrets

    @router.get("/projects/{project_id}/batches/{batch_id}/review")
    def get_batch_review(project_id: UUID, batch_id: UUID, user: Owner):
        token_project(user, project_id, hosted_only=True)
        artifact = store.batch_artifact(user, project_id, batch_id)
        with review_repository(user, project_id) as (gh, repo, known_secrets):
            originals = gh.read_review_base(repo, artifact["base_sha"], artifact["files"], MAX_SOURCE_BYTES)
            files = review_files(originals, artifact["files"], known_secrets)
            base = gh.base_sha(repo)
        return _public({
            **artifact, "files": files, "current_base_sha": base,
        })

    @router.get("/projects/{project_id}/batches/{batch_id}/base-status")
    def get_batch_base_status(project_id: UUID, batch_id: UUID, user: Owner):
        token_project(user, project_id, hosted_only=True)
        batch = store.batch(user, project_id, batch_id)
        if batch["status"] != "succeeded" or not batch["digest"]:
            raise Failure("batch_not_ready", "Verify this batch before checking its base commit.")
        with review_repository(user, project_id) as (gh, repo, _):
            return {"base_sha": batch["base_sha"], "current_base_sha": gh.base_sha(repo)}

    @router.post("/projects/{project_id}/batches/{batch_id}/publish", status_code=202)
    def publish_batch(project_id: UUID, batch_id: UUID, body: PublishBatch, user: Owner, key: Key):
        token_project(user, project_id, hosted_only=True)
        intent = {"publish": str(batch_id), "reviewed": body.digest}
        if body.retry_of:
            intent["retry_of"] = body.retry_of
        digest = settings.digest(intent)
        batch = store.queue_publication(
            user, project_id, batch_id, key, digest, body.digest,
            UUID(body.retry_of) if body.retry_of else None,
        )
        return _public(_public_batch(batch))

    async def read_batch(request: Request, user: Owner):
        # 200 KB of uploaded text can expand to six times that size in JSON escapes.
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > 1_300_000:
                raise Failure("invalid_batch", "Batch request is too large.")
            payload.extend(chunk)
        try:
            return BatchRequest.model_validate_json(payload)
        except ValidationError:
            raise Failure("invalid_batch", "Invalid batch inputs.") from None

    @router.post("/projects/{project_id}/batches", status_code=202)
    def submit_batch(project_id: UUID, user: Owner, key: Key, body: Annotated[BatchRequest, Depends(read_batch)]):
        project = token_project(user, project_id, hosted_only=True)
        if not project["active_version"]:
            raise Failure("approval_required", "Approve the project framework first.")
        if not approved_staging(body.staging_url, settings.staging_hosts):
            raise Failure("invalid_staging", "Use an approved staging URL.")
        saved = secrets().get(store.project_secret_ref(user, project_id))
        model = saved.get("ai_connection")
        github_token = saved.get("github_token")
        if not model or not github_token:
            raise Failure("access_denied", "Reconnect the repository and AI provider.")
        staging = {"staging_url": body.staging_url}
        if body.credentials:
            staging.update(body.credentials.model_dump())
        restricted = (github_token, ModelConnection.model_validate_json(model).api_key, staging.get("password"))
        if any(
            SECRET.search(value) or any(s and len(s) >= 4 and s in value for s in restricted)
            for item in body.files for value in (item.name, item.text)
        ):
            raise Failure("batch_secrets", "Do not upload credentials.")
        inputs = [
            {"name": item.name, "text": item.text.removeprefix("\ufeff"),
             "input_type": "feature" if item.name.lower().endswith(".feature") else "test_case"}
            for item in body.files
        ]
        digest = settings.digest({"batch": body.model_dump(exclude_unset=True)})
        ref = secrets().put(staging)
        try:
            row, created = store.submit_batch(
                user, project_id, key, digest, inputs, ref, body.framework_version,
            )
        except psycopg.OperationalError:
            # Do not delete a possibly committed entry.
            raise
        except Exception:
            discard(ref)
            raise
        if not created:
            discard(ref)
        return _public(_public_batch(row))

    app.include_router(router)
    return app


app = create_app()
