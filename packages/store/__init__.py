"""PostgreSQL transactions for project owners and leased background workers."""

from __future__ import annotations

from datetime import datetime
from hmac import compare_digest
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from packages.core import Failure, Repo

from .auth import AuthStore
from .github import GitHubStore
from .limits import check_job_limits

PROJECTS = """
SELECT p.id, p.name, p.repository_url, p.base_branch, p.staging_url,
       p.github_repo_id, p.installation_id, p.github_connected,
       p.provider, p.language, p.mcp_config, p.created_at,
       v.latest_version, v.active_version
FROM projects p LEFT JOIN project_versions v ON p.id = v.project_id
WHERE p.owner_id = %s
"""
FRAMEWORK = """
SELECT f.project_id, f.version, f.analysis_id, f.source_sha, f.proposed_rules,
       f.approved, f.approved_rules, f.approved_by, f.approved_at, f.created_at
FROM frameworks f JOIN projects p ON f.project_id = p.id
WHERE p.owner_id = %s AND p.id = %s AND f.version = %s
"""
LEASE = "id = %s AND status = 'running' AND lease_id = %s AND lease_until > clock_timestamp()"
UPDATABLE = {"stage", "repairs", "base_sha", "summary", "commit_sha", "test_result"}


def required(row):
    if row is None:
        raise Failure("not_found", "Record not found.")
    return row


def same_request(row, digest):
    if not compare_digest(row["digest"], digest):
        raise Failure("key_conflict", "This key was already used with different data.")
    return row["id"]


def _owner_row(conn, owner, project_id, *, lock=False):
    """Do not join the versions view here: a lock wait must precede the version read."""
    return required(
        conn.execute(
            "SELECT * FROM projects WHERE owner_id=%s AND id=%s" + (" FOR UPDATE" if lock else ""),
            (owner, project_id),
        ).fetchone()
    )


def _check_replacement(conn, row, repo, previous_ref):
    if (
        row["github_repo_id"] != repo.github_repo_id
        or row["base_branch"] != repo.base_branch
        or row["repository_url"].lower() != repo.repository_url.lower()
    ):
        raise Failure("access_denied", "Repository identity changed.")
    if row["secret_ref"] != previous_ref or conn.execute(
        "SELECT FROM jobs WHERE project_id=%s AND finished_at IS NULL LIMIT 1",
        (row["id"],),
    ).rowcount:
        raise Failure("connection_conflict", "Wait for active jobs and reload the project.")


def _page(conn, statement, params, cursor: tuple[datetime, UUID] | None):
    if cursor:
        statement += " AND (p.created_at, p.id) < (%s, %s)"
        params += cursor
    return conn.execute(
        statement + " ORDER BY p.created_at DESC, p.id DESC LIMIT 26", params
    ).fetchall()


def _lease_fields(fields, allowed):
    if not fields or not set(fields).issubset(allowed):
        raise ValueError("Invalid job fields")
    return sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(key)) for key in fields)


def _fenced(conn, job, assignments, params):
    result = conn.execute(
        sql.SQL("UPDATE jobs SET {} WHERE " + LEASE + " RETURNING id, project_id, base_sha").format(
            assignments
        ),
        (*params, job["id"], job["lease_id"]),
    ).fetchone()
    if not result:
        raise Failure("timeout", "Job lease expired.")
    return result


class Store(AuthStore, GitHubStore):
    def __init__(self, dsn: str):
        self.dsn = dsn

    def connect(self):
        return psycopg.connect(
            self.dsn,
            row_factory=dict_row,
            connect_timeout=5,
            options="-c timezone=UTC" if "options=" not in self.dsn else None,
        )

    def projects(self, owner, cursor=None):
        with self.connect() as conn:
            return _page(conn, PROJECTS, (owner,), cursor)

    def project(self, owner, project_id):
        with self.connect() as conn:
            return required(conn.execute(PROJECTS + " AND p.id=%s", (owner, project_id)).fetchone())

    def project_replay(self, owner, key, digest):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, create_digest AS digest FROM projects WHERE owner_id=%s AND create_key=%s",
                (owner, key),
            ).fetchone()
            return same_request(row, digest) if row else None

    def create_project(self, owner, key, digest, data: dict, repo: Repo, ref: str):
        """Return (id, inserted). A concurrent replay must discard its unused vault entry."""
        with self.connect() as conn:
            row = conn.execute(
                """
                INSERT INTO projects (owner_id, name, github_repo_id, repository_url, base_branch,
                    staging_url, provider, language, mcp_config, secret_ref, create_key, create_digest,
                    installation_id, github_connected)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING id
            """,
                (
                    owner,
                    data["name"],
                    repo.github_repo_id,
                    repo.repository_url,
                    repo.base_branch,
                    data["staging_url"],
                    data["provider"],
                    data["language"],
                    Jsonb(data["mcp_config"]),
                    ref,
                    key,
                    digest,
                    data["installation_id"],
                    True,
                ),
            ).fetchone()
            if row:
                return row["id"], True
            winner = conn.execute(
                "SELECT id, create_digest AS digest FROM projects WHERE owner_id=%s AND create_key=%s",
                (owner, key),
            ).fetchone()
            if winner:
                return same_request(winner, digest), False
            raise Failure("project_exists", "This repository and branch are already connected.")

    def project_secret_ref(self, owner, project_id) -> str:
        with self.connect() as conn:
            return _owner_row(conn, owner, project_id)["secret_ref"]

    def rotate(self, owner, project_id, repo: Repo, ref, previous_ref):
        with self.connect() as conn:
            row = _owner_row(conn, owner, project_id, lock=True)
            _check_replacement(conn, row, repo, previous_ref)
            conn.execute("UPDATE projects SET secret_ref=%s WHERE id=%s", (ref, project_id))
            return row["secret_ref"]

    def reconnect(self, owner, project_id, installation_id: int, repo: Repo, ref, previous_ref):
        """Atomically replace the vault reference and installation on an idle project."""
        with self.connect() as conn:
            row = _owner_row(conn, owner, project_id, lock=True)
            _check_replacement(conn, row, repo, previous_ref)
            if not conn.execute(
                """SELECT FROM auth_users u JOIN github_grants g USING(github_id)
                   WHERE u.owner_id=%s AND u.active
                     AND (g.expires_at>now() OR g.refresh_expires_at>now())""",
                (owner,),
            ).rowcount:
                raise Failure("access_denied", "Reconnect your GitHub account first.")
            conn.execute(
                """UPDATE projects SET secret_ref=%s, installation_id=%s, github_connected=true
                   WHERE id=%s""",
                (ref, installation_id, project_id),
            )
            return row["secret_ref"]

    def framework(self, owner, project_id, version):
        with self.connect() as conn:
            return required(conn.execute(FRAMEWORK, (owner, project_id, version)).fetchone())

    def approve(self, owner, project_id, version, rules):
        with self.connect() as conn:
            _owner_row(conn, owner, project_id, lock=True)
            params = (owner, project_id, version)
            row = required(conn.execute(FRAMEWORK, params).fetchone())
            if row["approved_rules"] == rules:
                return row
            latest = conn.execute(
                "SELECT latest_version FROM project_versions WHERE project_id=%s", (project_id,)
            ).fetchone()
            if row["approved"] or version != latest["latest_version"]:
                raise Failure("stale_version", "Reload the latest proposal before approving.")
            conn.execute(
                """
                UPDATE frameworks SET approved_by=%s, approved_rules=%s, approved_at=clock_timestamp()
                WHERE project_id=%s AND version=%s
            """,
                (owner, rules, project_id, version),
            )
            return conn.execute(FRAMEWORK, params).fetchone()

    def jobs(self, owner, project_id, cursor=None):
        with self.connect() as conn:
            _owner_row(conn, owner, project_id)
            return _page(
                conn, "SELECT * FROM job_results p WHERE p.project_id=%s", (project_id,), cursor
            )

    def job(self, owner, project_id, job_id):
        with self.connect() as conn:
            _owner_row(conn, owner, project_id)
            return required(
                conn.execute(
                    "SELECT * FROM job_results WHERE project_id=%s AND id=%s", (project_id, job_id)
                ).fetchone()
            )

    def submit(self, owner, project_id, key, digest, request):
        with self.connect() as conn:
            project = _owner_row(conn, owner, project_id, lock=True)
            existing = conn.execute(
                "SELECT id, request_digest AS digest FROM jobs WHERE project_id=%s AND request_key=%s",
                (project_id, key),
            ).fetchone()
            if existing:
                job_id = same_request(existing, digest)
            else:
                if not project["github_connected"]:
                    raise Failure("access_denied", "Reconnect this repository before starting a job.")
                version = None
                if request["kind"] == "generation":
                    row = conn.execute(
                        "SELECT active_version FROM project_versions WHERE project_id=%s",
                        (project_id,),
                    ).fetchone()
                    if not row or not row["active_version"]:
                        raise Failure("approval_required", "Approve the project framework first.")
                    version = row["active_version"]
                check_job_limits(conn, owner, request)
                row = conn.execute(
                    """
                    INSERT INTO jobs(project_id, request_key, request_digest, kind, framework_version,
                                     input_type, input_text)
                    VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
                """,
                    (
                        project_id,
                        key,
                        digest,
                        request["kind"],
                        version,
                        request.get("input_type"),
                        request.get("input_text"),
                    ),
                ).fetchone()
                if not row:
                    raise Failure("analysis_active", "Analysis already in progress.")
                job_id = row["id"]
            return conn.execute("SELECT * FROM job_results WHERE id=%s", (job_id,)).fetchone()

    def queued(self) -> list[str]:
        """A pending remote write gets one final reconciliation claim, never a fresh run."""
        with self.connect() as conn:
            conn.execute("""
                UPDATE jobs SET status='failed', lease_id=NULL, lease_until=NULL,
                       finished_at=now(), error_code='timeout',
                       summary=CASE WHEN commit_sha IS NULL THEN 'Job timed out.'
                         ELSE 'Check branch automation/' || id || ' for an interrupted publication.' END
                 WHERE ((status='running' AND lease_until <= now()) OR status='queued')
                   AND (attempts >= 3 OR created_at <= now() - interval '30 minutes')
                   AND (commit_sha IS NULL OR attempts >= 4)
            """)
            conn.execute("""
                UPDATE jobs SET status='queued', lease_id=NULL, lease_until=NULL
                 WHERE status='running' AND lease_until <= now()
            """)
            rows = conn.execute("""
                SELECT id FROM jobs WHERE status='queued' ORDER BY created_at, id LIMIT 500
            """).fetchall()
            return [str(row["id"]) for row in rows]

    def claim(self, job_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                UPDATE jobs SET status='running', attempts=attempts+1,
                    lease_id=gen_random_uuid(), lease_until=
                       CASE WHEN attempts >= 3 OR created_at <= now()-interval '30 minutes'
                            THEN now()+interval '60 seconds'
                            ELSE least(now()+interval '60 seconds',created_at+interval '30 minutes') END
                WHERE id=%s AND status='queued' AND (
                    (attempts < 3 AND created_at > now() - interval '30 minutes')
                    OR (commit_sha IS NOT NULL AND attempts < 4))
                RETURNING *, (attempts > 3 OR created_at <= now() - interval '30 minutes')
                             AS reconcile_only
            """,
                (job_id,),
            ).fetchone()
            if not row:
                return None
            row["project"] = conn.execute(
                "SELECT * FROM projects WHERE id=%s", (row["project_id"],)
            ).fetchone()
            row["rules"] = None
            if row["kind"] == "generation":
                row["rules"] = conn.execute(
                    """
                    SELECT approved_rules FROM frameworks
                     WHERE project_id=%s AND version=%s AND approved
                """,
                    (row["project_id"], row["framework_version"]),
                ).fetchone()["approved_rules"]
            return row

    def renew(self, job: dict) -> bool:
        with self.connect() as conn:
            return bool(
                conn.execute(
                    "UPDATE jobs SET lease_until=least(clock_timestamp()+interval '60 seconds',"
                    "created_at+interval '30 minutes') WHERE "
                    + LEASE
                    + " AND created_at > clock_timestamp()-interval '30 minutes' AND attempts <= 3",
                    (job["id"], job["lease_id"]),
                ).rowcount
            )

    def update(self, job: dict, **fields) -> None:
        with self.connect() as conn:
            _fenced(conn, job, _lease_fields(fields, UPDATABLE), fields.values())

    def finish(self, job: dict, status: str, **fields) -> None:
        if status not in {"succeeded", "failed", "blocked", "draft_pr"}:
            raise ValueError("Expected a terminal job status")
        with self.connect() as conn:
            assignments = _lease_fields(
                {"status": status, **fields}, UPDATABLE | {"pr_url", "error_code", "status"}
            )
            _fenced(
                conn,
                job,
                assignments
                + sql.SQL(", lease_id=NULL, lease_until=NULL, finished_at=clock_timestamp()"),
                (status, *fields.values()),
            )

    def propose(self, job: dict, rules: str) -> None:
        with self.connect() as conn:
            conn.execute("SELECT id FROM projects WHERE id=%s FOR UPDATE", (job["project_id"],))
            row = _fenced(
                conn,
                job,
                sql.SQL("""
                status='succeeded', stage='analyse', lease_id=NULL, lease_until=NULL,
                finished_at=clock_timestamp(), summary='Framework ready for review.'
            """),
                (),
            )
            conn.execute(
                """
                INSERT INTO frameworks(project_id, version, analysis_id, source_sha, proposed_rules)
                 SELECT %s, coalesce(max(version),0)+1, %s, %s, %s FROM frameworks WHERE project_id=%s
            """,
                (row["project_id"], row["id"], row["base_sha"], rules, row["project_id"]),
            )
