"""Read-only pilot health snapshot for an external monitor. Does not expose inputs or secrets."""

import json
import os

from packages.store import Store

QUERY = """
SELECT
    coalesce(extract(epoch FROM now() - min(created_at) FILTER (WHERE status='queued')), 0)::int
        AS oldest_queued_seconds,
    count(*) FILTER (WHERE status='queued') AS queued,
    count(*) FILTER (WHERE status='running') AS running,
    count(*) FILTER (WHERE finished_at > now()-interval '1 hour'
        AND stage IN ('analyse','retrieve','inspect','generate')
        AND error_code IN ('timeout','internal_error','mcp_unavailable')) AS inference_stage_failures_1h,
    count(*) FILTER (WHERE created_at > now()-interval '1 hour'
        AND publish_batch_id IS NOT NULL AND (attempts > 1 OR commit_sha IS NOT NULL)
        AND status IN ('queued','running','failed','blocked')) AS publication_recovery_pending_1h,
    count(*) FILTER (WHERE finished_at > now()-interval '1 hour'
        AND publish_batch_id IS NOT NULL AND status IN ('failed','blocked')
        AND error_code IN ('access_denied','publication_failed','timeout')) AS publication_failures_1h
FROM jobs
WHERE status IN ('queued','running') OR created_at > now()-interval '1 hour'
    OR finished_at > now()-interval '1 hour'
"""

THRESHOLDS = {
    "oldest_queued_seconds": ("PILOT_ALERT_QUEUE_SECONDS", 120),
    "inference_stage_failures_1h": ("PILOT_ALERT_INFERENCE_FAILURES", 3),
    "publication_recovery_pending_1h": ("PILOT_ALERT_RECOVERY_PENDING", 1),
    "publication_failures_1h": ("PILOT_ALERT_PUBLICATION_FAILURES", 2),
}


def main():
    with Store(os.environ["DATABASE_URL"]).connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        stats = conn.execute(QUERY).fetchone()
    alerts = [
        name
        for name, (setting, default) in THRESHOLDS.items()
        if stats[name] >= int(os.getenv(setting, str(default)))
    ]
    print(json.dumps({"metrics": stats, "alerts": alerts}))
    return bool(alerts)


if __name__ == "__main__":
    raise SystemExit(main())
