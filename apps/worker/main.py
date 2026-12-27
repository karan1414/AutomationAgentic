"""Run with celery -A apps.worker.main:app worker, plus python -m apps.worker.main."""

import logging
import os
import time
from contextlib import contextmanager

from celery import Celery

from packages.core import Failure
from packages.core.demo import OWNER, DemoRepository
from packages.core.profiles import approved_staging
from packages.github import GitHub
from packages.github.app import GitHubApp, InstallationRepository
from packages.github.token import TokenRepository
from packages.runtime.intelligence import IsolatedAgent
from packages.runtime.model import ModelConnection
from packages.runtime.sandbox import reap
from packages.runtime.vault import FileVault
from packages.store import Store
from packages.verification import Runner

from .flow import process

app = Celery("automation", broker=os.getenv("REDIS_URL", "redis://localhost:6379/0"))
app.conf.update(
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=1810,
    accept_content=["json"],
    broker_connection_retry_on_startup=True,
    task_serializer="json",
)


@contextmanager
def dependencies(project):
    vault = FileVault()
    raw = vault.get(project["secret_ref"])
    credentials = {k: raw[k] for k in ("username", "password", "mcp_token") if k in raw}
    secrets = tuple(v for k, v in credentials.items() if k != "username" and v)
    if project.get("github_access") == "token":
        if not os.getenv("EMAIL_AUTH_URL") or not raw.get("github_token"):
            raise Failure("access_denied", "Reconnect the GitHub repository.")
        if project.get("publish_reviewed_batch"):
            with GitHub(raw["github_token"]) as gh:
                yield TokenRepository(gh, project), None, None, (raw["github_token"],)
            return
        if not raw.get("ai_connection"):
            raise Failure("needs_input", "Set the project's AI provider credentials.")
        model = ModelConnection.model_validate_json(raw["ai_connection"])
        if ref := project.get("batch_staging_ref"):
            staging = vault.get(ref)
            hosts = {host.strip().lower() for host in os.getenv("STAGING_HOSTS", "").split(",")}
            if not approved_staging(staging["staging_url"], hosts):
                raise Failure("needs_input", "The staging hostname is no longer approved.")
            project = {**project, "staging_url": staging["staging_url"]}
            credentials = {k: staging[k] for k in ("username", "password") if k in staging}
            secrets = (credentials.get("password"),)
        with GitHub(raw["github_token"]) as gh:
            yield (
                TokenRepository(gh, project, writes_enabled=False),
                IsolatedAgent(project, credentials, model=model),
                Runner(project, credentials),
                (*secrets, raw["github_token"], model.api_key),
            )
        return
    if project["owner_id"] == OWNER:
        if os.getenv("LOCAL_DEMO") != "1":
            raise Failure("access_denied", "Local demo mode is disabled.")
        token = raw.get("github_token")
        if token:
            with GitHub(token) as gh:
                yield (
                    TokenRepository(gh, project),
                    IsolatedAgent(project, credentials),
                    Runner(project, credentials),
                    (*secrets, token),
                )
            return
        github = DemoRepository()
    else:
        github = InstallationRepository(GitHubApp(Store(os.environ["DATABASE_URL"])), project)
    yield github, IsolatedAgent(project, credentials), Runner(project, credentials), secrets


@app.task(name="automation.execute")
def execute(job_id):
    process(job_id, Store(os.environ["DATABASE_URL"]), dependencies)


def dispatch():
    store = Store(os.environ["DATABASE_URL"])
    last_reap = 0
    while True:
        try:
            for job_id in store.queued():
                execute.apply_async(args=[str(job_id)], expires=30)
            if time.monotonic() - last_reap >= 60:
                last_reap = time.monotonic()
                reap()
                store.cleanup_auth()
        except Exception as exc:
            logging.warning("Dispatcher retry: %s", type(exc).__name__)
        time.sleep(5)


if __name__ == "__main__":
    dispatch()
