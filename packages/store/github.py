"""Server-side GitHub App grants, installation state, and revocations."""

import json
import os
from collections.abc import Callable
from typing import Protocol

import psycopg
from cryptography.fernet import Fernet, InvalidToken

from packages.core import Failure


def denied():
    return Failure("access_denied", "Reconnect your GitHub account and repository.")


def _cipher():
    try:
        return Fernet(os.environ["VAULT_KEY"])
    except (KeyError, ValueError):
        raise Failure("unavailable", "Configure the credential vault.") from None


def _write_grant(conn, github_id, response):
    """Accept only rotating GitHub App grants. Never store the raw provider response."""
    try:
        access, refresh = response["access_token"], response["refresh_token"]
        ttl, refresh_ttl = response["expires_in"], response["refresh_token_expires_in"]
        if not all(
            isinstance(v, str)
            and v.isascii()
            and v.isprintable()
            and v
            and not any(c.isspace() for c in v)
            for v in (access, refresh)
        ) or not all(type(v) is int and 0 < v <= 31536000 for v in (ttl, refresh_ttl)):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise denied() from None
    payload = json.dumps(dict(github_id=github_id, access=access, refresh=refresh)).encode()
    conn.execute(
        """INSERT INTO github_grants(github_id,ciphertext,expires_at,refresh_expires_at)
           VALUES (%s,%s,now()+make_interval(secs=>%s),now()+make_interval(secs=>%s))
           ON CONFLICT (github_id) DO UPDATE SET ciphertext=excluded.ciphertext,
               expires_at=excluded.expires_at, refresh_expires_at=excluded.refresh_expires_at,
               updated_at=now()""",
        (github_id, _cipher().encrypt(payload), ttl, refresh_ttl),
    )
    return access


def _revoke_grant(conn, github_id):
    conn.execute("DELETE FROM github_grants WHERE github_id=%s", (github_id,))
    conn.execute(
        """UPDATE projects SET github_connected=false
           WHERE owner_id=(SELECT owner_id FROM auth_users WHERE github_id=%s)""",
        (github_id,),
    )


class GitHubStore(Protocol):
    def connect(self) -> psycopg.Connection: ...

    def save_grant(self, github_id: int, token_response: dict) -> None:
        with self.connect() as conn:
            if not conn.execute(
                "SELECT FROM auth_users WHERE github_id=%s AND active FOR SHARE", (github_id,)
            ).rowcount:
                raise denied()
            _write_grant(conn, github_id, token_response)

    def user_token(self, owner_id: str, refresh_callback: Callable[[str], dict]) -> str:
        """Serialize rotating refreshes across API and worker via a per-user row lock."""
        with self.connect() as conn:
            row = conn.execute(
                """SELECT g.github_id, g.ciphertext,
                          g.expires_at > now()+interval '1 minute' AS usable,
                          g.refresh_expires_at > now() AS renewable
                     FROM github_grants g JOIN auth_users u USING(github_id)
                    WHERE u.owner_id=%s AND u.active FOR UPDATE OF g""",
                (owner_id,),
            ).fetchone()
            if not row:
                raise denied()
            try:
                grant = json.loads(_cipher().decrypt(row["ciphertext"]))
                if grant["github_id"] != row["github_id"]:
                    raise denied()
            except (InvalidToken, KeyError, ValueError, TypeError):
                raise denied() from None
            if row["usable"]:
                return grant["access"]
            if row["renewable"]:
                try:
                    response = refresh_callback(grant["refresh"])
                    return _write_grant(conn, row["github_id"], response)
                except Failure as exc:
                    if exc.code != "access_denied":
                        raise  # Provider outage: do not discard a potentially usable grant.
            _revoke_grant(conn, row["github_id"])
        # Commit invalidation before reporting the failure.
        raise denied()

    def check_connection(
        self, owner_id: str, installation_id: int, github_repo_id: int, project_id
    ) -> int:
        with self.connect() as conn:
            row = conn.execute(
                """SELECT u.github_id FROM projects p JOIN auth_users u USING(owner_id)
                   JOIN github_grants g USING(github_id)
                   WHERE p.owner_id=%s AND p.installation_id=%s AND p.github_repo_id=%s
                     AND p.id=%s AND p.github_connected AND u.active
                     AND (g.expires_at>now() OR g.refresh_expires_at>now())""",
                (owner_id, installation_id, github_repo_id, project_id),
            ).fetchone()
            if not row:
                raise denied()
            return row["github_id"]

    def save_setup(self, state_digest: bytes, session_digest: bytes) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO github_setup_states(state_digest,session_digest) VALUES (%s,%s)",
                (state_digest, session_digest),
            )

    def consume_setup(self, state_digest: bytes, session_digest: bytes) -> bool:
        with self.connect() as conn:
            return bool(
                conn.execute(
                    """DELETE FROM github_setup_states s USING auth_sessions a
                       WHERE s.state_digest=%s AND s.session_digest=%s AND s.expires_at>now()
                         AND s.session_digest=a.digest AND a.revoked_at IS NULL
                         AND a.last_seen_at>now()-interval '8 hours' AND a.expires_at>now()""",
                    (state_digest, session_digest),
                ).rowcount
            )

    def webhook(self, delivery: str, event: str, payload: dict) -> bool:
        """The API verified signature and shape. Duplicates are acknowledged without effects."""
        with self.connect() as conn:
            if not conn.execute(
                "INSERT INTO github_deliveries(delivery) VALUES (%s) ON CONFLICT DO NOTHING",
                (delivery,),
            ).rowcount:
                return False
            action = payload.get("action")
            if event == "github_app_authorization" and action == "revoked":
                _revoke_grant(conn, payload["sender"]["id"])
            elif event == "installation" and action in ("deleted", "suspend"):
                conn.execute(
                    "UPDATE projects SET github_connected=false WHERE installation_id=%s",
                    (payload["installation"]["id"],),
                )
            elif event == "installation_repositories" and action == "removed":
                repo_ids = [repo["id"] for repo in payload["repositories_removed"]]
                conn.execute(
                    """UPDATE projects SET github_connected=false
                       WHERE installation_id=%s AND github_repo_id=ANY(%s)""",
                    (payload["installation"]["id"], repo_ids),
                )
            return True
