"""AutomationAgentic HTTP API. All records are scoped to the verified application owner."""

import logging
from collections.abc import Callable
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
from starlette.exceptions import HTTPException

from packages.core import Failure, Repo, Vault
from packages.core.profiles import profiles
from packages.store import Store

from .inputs import SECRET, Analysis, Approval, Credentials, Generation, Project
from .security import Settings

log = logging.getLogger(__name__)
Key = Annotated[UUID, Header(alias="Idempotency-Key")]
Version = Annotated[int, RouteParam(ge=1)]
Cursor = Annotated[str | None, Query(min_length=1, max_length=1024)]
ERRORS = {
    "unauthenticated": (401, "Sign in with a valid application token."),
    "access_denied": (403, "Check your GitHub token and repository permissions."),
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
    return JSONResponse(
        {"code": code, "message": message, "request_id": request.state.request_id},
        status_code=status,
    )


def _public(row):
    return jsonable_encoder(row, exclude_none=True)


def _digest(settings, body):
    return settings.digest(body.model_dump(exclude_unset=True))


def _verify_default(url, branch, token):
    from packages.github import verify_repo

    return verify_repo(url, branch, token)


def create_app(
    settings: Settings | None = None,
    *,
    vault: Vault | None = None,
    verify_repo: Callable[[str, str | None, str], Repo] | None = None,
    store: Store | None = None,
):
    settings = settings or Settings.from_env()
    store = store or Store(settings.database_url)
    verify = verify_repo or _verify_default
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

    def owner(authorization: Annotated[str | None, Header()] = None):
        return settings.owner(authorization)

    Owner = Annotated[str, Depends(owner)]
    router = APIRouter(prefix="/api/v1")

    def page(user, collection, rows):
        result = {"items": _public(rows[:25])}
        if len(rows) > 25:
            result["next_cursor"] = settings.cursor(user, collection, rows[24])
        return result

    @app.get("/healthz", include_in_schema=False)
    def health():
        if not settings.database_url or not settings.jwt_secret or not settings.hmac_key:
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
        repo = verify(body.repository_url, body.base_branch, body.credentials.github_token)
        ref = secrets().put(body.credentials.model_dump(exclude_none=True))
        try:
            project_id, created = store.create_project(
                user, key, digest, body.model_dump(exclude={"credentials"}), repo, ref
            )
        except psycopg.OperationalError:
            # Lost COMMIT reply: don't delete a possibly live entry.
            raise
        except Exception:
            discard(ref)
            raise
        if not created:
            discard(ref)
        return _public(store.project(user, project_id))

    @router.get("/projects/{project_id}")
    def get_project(project_id: UUID, user: Owner):
        return _public(store.project(user, project_id))

    @router.put("/projects/{project_id}/credentials", status_code=204)
    def replace_credentials(project_id: UUID, body: Credentials, user: Owner):
        project = store.project(user, project_id)
        repo = verify(project["repository_url"], project["base_branch"], body.github_token)
        ref = secrets().put(body.model_dump(exclude_none=True))
        try:
            old_ref = store.rotate(user, project_id, repo, ref)
        except psycopg.OperationalError:
            raise
        except Exception:
            discard(ref)
            raise
        discard(old_ref)

    @router.get("/projects/{project_id}/frameworks/{version}")
    def framework(project_id: UUID, version: Version, user: Owner):
        return _public(store.framework(user, project_id, version))

    @router.put("/projects/{project_id}/frameworks/{version}/approval")
    def approve(project_id: UUID, version: Version, body: Approval, user: Owner):
        if SECRET.search(body.rules):
            raise Failure("invalid_input", "Remove secrets before approval.")
        return _public(store.approve(user, project_id, version, body.rules))

    @router.get("/projects/{project_id}/jobs")
    def list_jobs(project_id: UUID, user: Owner, cursor: Cursor = None):
        collection = f"jobs/{project_id}"
        position = settings.position(user, collection, cursor)
        return page(user, collection, store.jobs(user, project_id, position))

    @router.post("/projects/{project_id}/jobs", status_code=202)
    def submit(project_id: UUID, body: Analysis | Generation, user: Owner, key: Key):
        if isinstance(body, Generation) and SECRET.search(body.input_text):
            raise Failure("invalid_input", "Remove secrets before submitting the case.")
        return _public(
            store.submit(user, project_id, key, _digest(settings, body), body.model_dump())
        )

    @router.get("/projects/{project_id}/jobs/{job_id}")
    def get_job(project_id: UUID, job_id: UUID, user: Owner):
        return _public(store.job(user, project_id, job_id))

    app.include_router(router)
    return app


app = create_app()
