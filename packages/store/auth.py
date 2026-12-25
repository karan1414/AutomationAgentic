"""PostgreSQL-backed browser sessions. No cleartext session IDs or GitHub access tokens."""

from typing import Protocol

import psycopg

from packages.core import Failure


class AuthStore(Protocol):
    def connect(self) -> psycopg.Connection: ...

    def save_oauth(self, state_digest: bytes, browser_digest: bytes, verifier: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO oauth_states(state_digest,browser_digest,verifier) VALUES (%s,%s,%s)",
                (state_digest, browser_digest, verifier),
            )

    def consume_oauth(self, state_digest: bytes, browser_digest: bytes) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                """DELETE FROM oauth_states
                   WHERE state_digest=%s AND browser_digest=%s AND expires_at>now()
                   RETURNING verifier""",
                (state_digest, browser_digest),
            ).fetchone()
            return row["verifier"] if row else None

    def create_session(
        self, github_id: int, login: str, digest: bytes, previous: bytes | None = None
    ) -> dict:
        with self.connect() as conn:
            # Even an old deployment using "github" as its JWT issuer needs explicit binding.
            # Only allow an existing owner key when it has already been bound to this ID.
            user = conn.execute(
                """INSERT INTO auth_users(github_id,login)
                   SELECT %s, %s WHERE EXISTS (SELECT FROM auth_users WHERE github_id=%s)
                      OR NOT EXISTS (SELECT FROM projects WHERE owner_id=%s)
                   ON CONFLICT (github_id) DO UPDATE SET login=excluded.login
                       WHERE auth_users.active
                   RETURNING github_id,login,owner_id""",
                (github_id, login, github_id, f"github:{github_id}"),
            ).fetchone()
            if not user:
                raise Failure("access_denied", "This account cannot sign in.")
            if previous:
                conn.execute(
                    "UPDATE auth_sessions SET revoked_at=now() WHERE digest=%s AND revoked_at IS NULL",
                    (previous,),
                )
            conn.execute(
                "INSERT INTO auth_sessions(digest,github_id) VALUES (%s,%s)", (digest, github_id)
            )
            return user

    def session(self, digest: bytes) -> dict | None:
        with self.connect() as conn:
            return conn.execute(
                """UPDATE auth_sessions s SET last_seen_at=now()
                   FROM auth_users u WHERE s.github_id=u.github_id AND u.active
                     AND s.digest=%s AND s.revoked_at IS NULL AND s.expires_at>now()
                     AND s.last_seen_at > now()-interval '8 hours'
                   RETURNING u.github_id,u.login,u.owner_id""",
                (digest,),
            ).fetchone()

    def revoke_session(self, digest: bytes) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE auth_sessions SET revoked_at=now() WHERE digest=%s AND revoked_at IS NULL",
                (digest,),
            )

    def cleanup_auth(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM oauth_states WHERE expires_at<=now()")
            conn.execute("DELETE FROM github_setup_states WHERE expires_at<=now()")
            conn.execute(
                """DELETE FROM auth_sessions WHERE expires_at<=now() OR revoked_at IS NOT NULL
                   OR last_seen_at<=now()-interval '8 hours'"""
            )
