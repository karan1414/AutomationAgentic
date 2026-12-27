"""PostgreSQL transactions for project owners and leased background workers."""

from __future__ import annotations

import os
from dataclasses import asdict
from datetime import datetime
from hmac import compare_digest
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from packages.core import COVERAGE_VERSION, Failure, Repo, RepositoryFindings

from .auth import AuthStore
from .github import GitHubStore
from .limits import check_job_limits

PROJECTS = """
SELECT p.id, p.name, p.repository_url, p.base_branch, p.staging_url,
       p.github_repo_id, p.installation_id, p.github_connected,
       CASE WHEN p.github_access = 'token' THEN p.github_access END AS github_access,
       p.provider, p.language, p.mcp_config, p.created_at,
       v.latest_version, v.active_version
FROM projects p LEFT JOIN project_versions v ON p.id = v.project_id
WHERE p.owner_id = %s
"""
FRAMEWORK = """
SELECT f.project_id, f.version, f.analysis_id, f.source_sha, f.proposed_rules,
       f.findings, f.approved, f.approved_rules, f.approved_by, f.approved_at, f.created_at
FROM frameworks f JOIN projects p ON f.project_id = p.id
WHERE p.owner_id = %s AND p.id = %s AND f.version = %s
"""
PUBLICATION = """jsonb_strip_nulls(jsonb_build_object(
          'id', attempt.id,
          'status', CASE WHEN attempt.status IN ('succeeded','draft_pr') THEN 'published'
                        WHEN attempt.status IN ('blocked','failed') THEN 'failed' ELSE attempt.status END,
          'pr_url', attempt.pr_url,
          'error_code', attempt.error_code,
          'summary', CASE WHEN attempt.status IN ('blocked','failed') THEN attempt.summary END
      ))"""
BATCHES = f"""
SELECT p.id, p.project_id, p.framework_version, p.base_sha, p.status, p.stage,
       p.created_at, p.finished_at, p.summary, p.test_result, b.results, b.digest,
       publication.result AS publication,
       (b.artifact->>'coverage_version' = '{COVERAGE_VERSION}') IS TRUE AS current_coverage
  FROM jobs p JOIN verification_batches b ON b.job_id=p.id
  LEFT JOIN LATERAL (
      SELECT {PUBLICATION} AS result FROM jobs attempt WHERE attempt.publish_batch_id=p.id
      ORDER BY attempt.created_at DESC, attempt.id DESC LIMIT 1
  ) publication ON true
 WHERE p.project_id=%s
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


def _approved_version(conn, project_id):
    row = conn.execute(
        "SELECT active_version FROM project_versions WHERE project_id=%s", (project_id,)
    ).fetchone()
    if not row or not row["active_version"]:
        raise Failure("approval_required", "Approve the project framework first.")
    return row["active_version"]


def _pending_results(inputs):
    return [{"name": item["name"], "status": "pending"} for item in inputs]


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
                    installation_id, github_connected, github_access)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING id
            """,
                (
                    owner,
                    data["name"],
                    repo.github_repo_id,
                    repo.repository_url,
                    repo.base_branch,
                    data.get("staging_url"),
                    data["provider"],
                    data["language"],
                    Jsonb(data["mcp_config"]),
                    ref,
                    key,
                    digest,
                    data.get("installation_id"),
                    True,
                    data.get("github_access", "installation"),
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

    def prepare_analysis(self, owner, project_id, key, digest):
        with self.connect() as conn:
            project = _owner_row(conn, owner, project_id, lock=True)
            existing = conn.execute(
                "SELECT id, request_digest AS digest FROM jobs WHERE project_id=%s AND request_key=%s",
                (project_id, key),
            ).fetchone()
            if existing:
                job_id = same_request(existing, digest)
                return required(conn.execute("SELECT * FROM job_results WHERE id=%s", (job_id,)).fetchone()), None
            if conn.execute("SELECT 1 FROM publish_intents WHERE project_id=%s AND request_key=%s",
                            (project_id, key)).fetchone():
                raise Failure("key_conflict", "This key was already used with different data.")
            if project["github_access"] != "token" or not project["github_connected"]:
                raise Failure("access_denied", "Reconnect GitHub before analyzing.")
            if conn.execute(
                "SELECT 1 FROM jobs WHERE project_id=%s AND kind='analysis' AND finished_at IS NULL",
                (project_id,),
            ).fetchone():
                raise Failure("analysis_active", "Repository analysis is already running.")
            check_job_limits(conn, owner, {"kind": "analysis"})
            conn.execute("DELETE FROM analysis_preflights WHERE requested_at <= now() - interval '1 minute'")
            count = conn.execute(
                "SELECT count(*) AS n FROM analysis_preflights WHERE owner_id=%s", (owner,),
            ).fetchone()["n"]
            if count >= int(os.getenv("JOBS_PER_MINUTE", "60")):
                raise Failure("rate_limited", "Too many connection checks. Wait a minute and retry.")
            conn.execute("INSERT INTO analysis_preflights(owner_id) VALUES (%s)", (owner,))
            return None, project

    def submit(self, owner, project_id, key, digest, request, *, checked_ref=None):
        with self.connect() as conn:
            project = _owner_row(conn, owner, project_id, lock=True)
            if conn.execute("SELECT 1 FROM publish_intents WHERE project_id=%s AND request_key=%s",
                            (project_id, key)).fetchone():
                raise Failure("key_conflict", "This key was already used with different data.")
            existing = conn.execute(
                "SELECT id, request_digest AS digest FROM jobs WHERE project_id=%s AND request_key=%s",
                (project_id, key),
            ).fetchone()
            if existing:
                job_id = same_request(existing, digest)
            else:
                if checked_ref is not None and project["secret_ref"] != checked_ref:
                    raise Failure("connection_conflict", "Project credentials changed. Check them again.")
                if not project["github_connected"]:
                    raise Failure("access_denied", "Reconnect this repository before starting a job.")
                version = None
                if request["kind"] == "generation":
                    version = _approved_version(conn, project_id)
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

    def batches(self, owner, project_id, cursor=None):
        with self.connect() as conn:
            _owner_row(conn, owner, project_id)
            return _page(conn, BATCHES, (project_id,), cursor)

    def batch(self, owner, project_id, batch_id):
        with self.connect() as conn:
            _owner_row(conn, owner, project_id)
            return required(conn.execute(BATCHES + " AND p.id=%s", (project_id, batch_id)).fetchone())

    def batch_artifact(self, owner, project_id, batch_id):
        with self.connect() as conn:
            _owner_row(conn, owner, project_id)
            row = required(conn.execute(
                """
                SELECT b.artifact, b.digest, j.status FROM verification_batches b JOIN jobs j ON j.id=b.job_id
                WHERE j.project_id=%s AND j.id=%s
                """,
                (project_id, batch_id),
            ).fetchone())
            if row["status"] != "succeeded" or not row["artifact"]:
                raise Failure("batch_not_ready", "There is no verified artifact for this batch.")
            return {**row["artifact"], "digest": row["digest"]}

    def submit_batch(self, owner, project_id, key, digest, inputs, staging_ref, version):
        with self.connect() as conn:
            project = _owner_row(conn, owner, project_id, lock=True)
            if project["github_access"] != "token":
                raise Failure("not_found", "Token-connected project required.")
            if conn.execute("SELECT 1 FROM publish_intents WHERE project_id=%s AND request_key=%s",
                            (project_id, key)).fetchone():
                raise Failure("key_conflict", "This key was already used with different data.")
            existing = conn.execute(
                """
                SELECT id, request_digest AS digest FROM jobs
                WHERE project_id=%s AND request_key=%s
                """,
                (project_id, key),
            ).fetchone()
            if existing:
                job_id = same_request(existing, digest)
                return required(conn.execute(BATCHES + " AND p.id=%s", (project_id, job_id)).fetchone()), False
            if not project["github_connected"]:
                raise Failure("access_denied", "Reconnect this repository.")
            if version != _approved_version(conn, project_id):
                raise Failure("stale_version", "Reload the current approved rules.")
            check_job_limits(conn, owner, {"kind": "generation", "work_items": len(inputs)})
            job_id = conn.execute(
                """
                INSERT INTO jobs(project_id, request_key, request_digest, kind, framework_version,
                                 review_only, work_items)
                VALUES (%s,%s,%s,'generation',%s,true,%s) RETURNING id
                """,
                (project_id, key, digest, version, len(inputs)),
            ).fetchone()["id"]
            conn.execute(
                """
                INSERT INTO verification_batches(job_id,inputs,staging_ref,results)
                VALUES (%s,%s,%s,%s)
                """,
                (job_id, Jsonb(inputs), staging_ref, Jsonb(_pending_results(inputs))),
            )
            return conn.execute(BATCHES + " AND p.id=%s", (project_id, job_id)).fetchone(), True

    def record_batch(self, job, results):
        with self.connect() as conn:
            _fenced(conn, job, sql.SQL("stage=stage"), ())
            conn.execute(
                "UPDATE verification_batches SET results=%s WHERE job_id=%s",
                (Jsonb(results), job["id"]),
            )

    def queue_publication(self, owner, project_id, batch_id, key, request_digest, reviewed, retry_of=None):
        with self.connect() as conn:
            project = _owner_row(conn, owner, project_id, lock=True)
            if project["github_access"] != "token":
                raise Failure("not_found", "Token-connected project required.")
            batch = required(conn.execute(
                BATCHES + " AND p.id=%s", (project_id, batch_id),
            ).fetchone())
            if batch["status"] != "succeeded" or not batch["digest"]:
                raise Failure("batch_not_ready", "Verify this batch before publishing.")
            if not compare_digest(batch["digest"], reviewed):
                raise Failure("review_mismatch", "Reload and review the saved changes before publishing.")

            saved = conn.execute(
                """SELECT attempt_id AS id, request_digest AS digest FROM publish_intents
                   WHERE project_id=%s AND request_key=%s""",
                (project_id, key),
            ).fetchone()
            if saved:
                attempt_id = same_request(saved, request_digest)
                batch["publication"] = required(conn.execute(
                    f"SELECT {PUBLICATION} AS result FROM jobs attempt WHERE attempt.id=%s",
                    (attempt_id,),
                ).fetchone())["result"]
                return batch
            if conn.execute("SELECT 1 FROM jobs WHERE project_id=%s AND request_key=%s",
                            (project_id, key)).fetchone():
                raise Failure("key_conflict", "This key was already used with different data.")

            latest = batch["publication"]
            if retry_of and not conn.execute(
                "SELECT 1 FROM jobs WHERE id=%s AND publish_batch_id=%s AND status IN ('failed','blocked')",
                (retry_of, batch_id),
            ).fetchone():
                raise Failure("retry_unavailable", "Select a failed publication attempt to retry.")
            if latest and latest.get("error_code") == "stale_base":
                raise Failure("stale_base", "Verify a new batch against the updated base branch.")
            if latest and (not retry_of or UUID(latest["id"]) != retry_of):
                attempt_id = latest["id"]
            else:
                if not batch["current_coverage"]:
                    raise Failure("reverify_required", "Verify a new batch with current assertion checks.")
                if not project["github_connected"]:
                    raise Failure("access_denied", "Reconnect the GitHub repository before publishing.")
                check_job_limits(conn, owner, {"kind": "publish"})
                checkpoint = None
                if retry_of:
                    checkpoint = conn.execute("SELECT commit_sha FROM jobs WHERE id=%s",
                                              (retry_of,)).fetchone()["commit_sha"]
                attempt_id = conn.execute(
                    """
                    INSERT INTO jobs(project_id, request_key, request_digest, kind, framework_version,
                                     stage, base_sha, publish_batch_id, review_digest, commit_sha,
                                     test_result, created_at)
                    VALUES (%s,%s,%s,'generation',%s,'publish',%s,%s,%s,%s,%s,clock_timestamp())
                    RETURNING id
                    """,
                    (project_id, key, request_digest, batch["framework_version"], batch["base_sha"],
                     batch_id, reviewed, checkpoint, batch["test_result"]),
                ).fetchone()["id"]
            conn.execute(
                """INSERT INTO publish_intents(project_id,request_key,request_digest,attempt_id)
                   VALUES (%s,%s,%s,%s)""",
                (project_id, key, request_digest, attempt_id),
            )
            return conn.execute(BATCHES + " AND p.id=%s", (project_id, batch_id)).fetchone()

    def finish_batch(self, job, results, summary, artifact, digest):
        with self.connect() as conn:
            if artifact is None:
                completion = sql.SQL("status='blocked', error_code='verification_failed'")
                params = (summary,)
            else:
                completion = sql.SQL("status='succeeded', stage='verify', test_result=%s")
                params = (artifact["test_result"], summary)
            _fenced(conn, job, completion + sql.SQL("""
                , summary=%s, lease_id=NULL, lease_until=NULL, finished_at=clock_timestamp()
            """), params)
            conn.execute(
                "UPDATE verification_batches SET results=%s, artifact=%s, digest=%s WHERE job_id=%s",
                (Jsonb(results), Jsonb(artifact) if artifact else None, digest, job["id"]),
            )

    def queued(self) -> list[str]:
        """A pending remote write gets one final reconciliation claim, never a fresh run."""
        with self.connect() as conn:
            conn.execute("""
                UPDATE jobs SET status='failed', lease_id=NULL, lease_until=NULL,
                       finished_at=now(), error_code='timeout',
                       summary=CASE WHEN commit_sha IS NULL THEN 'Job timed out.'
                         ELSE 'Check branch automation/' || coalesce(publish_batch_id,id) || ' for an interrupted publication.' END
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
            if row.get("publish_batch_id"):
                row["publication"] = conn.execute(
                    """
                    SELECT b.artifact, b.digest FROM verification_batches b JOIN jobs verified ON verified.id=b.job_id
                    WHERE b.job_id=%s AND verified.project_id=%s AND verified.status='succeeded'
                      AND verified.review_only AND verified.framework_version=%s AND verified.base_sha=%s
                    """,
                    (row["publish_batch_id"], row["project_id"], row["framework_version"], row["base_sha"]),
                ).fetchone()
            elif row["kind"] == "generation":
                row["rules"] = conn.execute(
                    """
                    SELECT approved_rules FROM frameworks
                     WHERE project_id=%s AND version=%s AND approved
                """,
                    (row["project_id"], row["framework_version"]),
                ).fetchone()["approved_rules"]
            if row["review_only"]:
                row["batch"] = required(conn.execute(
                    "SELECT inputs, staging_ref FROM verification_batches WHERE job_id=%s",
                    (row["id"],),
                ).fetchone())
                conn.execute(
                    "UPDATE verification_batches SET results=%s WHERE job_id=%s",
                    (Jsonb(_pending_results(row["batch"]["inputs"])), row["id"]),
                )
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

    def propose(self, job: dict, rules: str, findings: RepositoryFindings | None = None) -> None:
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
                INSERT INTO frameworks(project_id, version, analysis_id, source_sha, proposed_rules, findings)
                 SELECT %s, coalesce(max(version),0)+1, %s, %s, %s, %s FROM frameworks WHERE project_id=%s
            """,
                (
                    row["project_id"], row["id"], row["base_sha"], rules,
                    Jsonb(asdict(findings)) if findings else None, row["project_id"],
                ),
            )
