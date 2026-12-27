"""Owner-wide admission limits. The submit transaction already checked for a replay."""

import os

from packages.core import Failure


def check_job_limits(conn, owner, request):
    # Serialize across *different* projects for this owner. No provider call in the lock.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (owner,))
    row = conn.execute(
        """
        SELECT count(*) FILTER (WHERE j.finished_at IS NULL) AS active,
               count(*) FILTER (WHERE j.created_at > now() - interval '1 minute') AS recent,
               count(*) FILTER (WHERE j.kind = 'analysis' AND
                    j.created_at > now() - interval '24 hours') AS analyses,
               coalesce(sum(j.work_items) FILTER (WHERE j.kind = 'generation' AND j.publish_batch_id IS NULL AND
                    j.created_at > now() - interval '24 hours'), 0) AS generations
        FROM jobs j JOIN projects p ON p.id=j.project_id
        WHERE p.owner_id=%s AND (j.finished_at IS NULL OR
            j.created_at > now() - interval '24 hours')
        """,
        (owner,),
    ).fetchone()
    # Reserve the configured worst-case cost of the whole job, including retries.
    # These are operator-set spending units, not a claim about a provider's billing.
    analysis = int(os.getenv("ANALYSIS_UNITS", "1"))
    generation = int(os.getenv("GENERATION_UNITS", "10"))
    if min(analysis, generation) <= 0:
        raise Failure("unavailable", "Invalid job budget configuration.")
    used = row["analyses"] * analysis + row["generations"] * generation
    charge = {
        "analysis": analysis, "generation": generation * request.get("work_items", 1), "publish": 0,
    }[request["kind"]]
    if (
        row["active"] >= int(os.getenv("MAX_ACTIVE_JOBS", "32"))
        or row["recent"] >= int(os.getenv("JOBS_PER_MINUTE", "60"))
        or used + charge > int(os.getenv("DAILY_JOB_UNITS", "500"))
    ):
        raise Failure("rate_limited", "Owner job quota reached.")
