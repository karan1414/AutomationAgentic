"""App identity and request integrity are separate from project integration credentials."""

import hmac
import json
import os
import re
from base64 import b64decode, urlsafe_b64encode
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

import jwt

from packages.core import Failure


@dataclass(frozen=True, repr=False)
class Settings:
    database_url: str
    jwt_secret: str
    hmac_key: str
    staging_hosts: tuple[str, ...]
    jwt_issuer: str = "automation"
    jwt_audience: str = "automation-web"
    public_origin: str = "http://127.0.0.1:3030"
    github_client_id: str = ""
    github_client_secret: str = ""
    github_allowed_user_ids: frozenset[int] = frozenset()
    allow_local_bearer: bool = False
    github_app_enabled: bool = False
    github_app_slug: str = ""
    github_webhook_secret: str = ""
    local_demo: bool = False
    email_auth_url: str = ""
    email_auth_key: str = ""
    email_allowed: frozenset[str] = frozenset()
    email_auth_local: bool = False

    def __post_init__(self):
        if self.local_demo and not self.loopback:
            raise ValueError("LOCAL_DEMO requires a loopback PUBLIC_ORIGIN.")
        if self.email_auth_local and (
            not self.loopback or self.email_auth_url != "http://pilot-auth:9999"
        ):
            raise ValueError("The local email demo requires loopback and the pilot-auth container.")
        if self.email_enabled and (
            (not self.email_auth_local
             and not re.fullmatch(r"https://[a-z0-9-]+\.supabase\.co", self.email_auth_url))
            or not self.email_auth_key
            or not self.email_allowed
            or not self.hmac_key
            or self.local_demo
            or self.allow_local_bearer
            or self.github_app_enabled
        ):
            raise ValueError(
                "Configure email auth and disable local demo, bearer and GitHub App modes."
            )
        # This is operator configuration, not an incoming Host/Forwarded header.
        origin = urlsplit(self.public_origin)
        if (
            not re.fullmatch(r"https?://(?:[a-zA-Z0-9.-]+|\[::1\])(?::[0-9]+)?", self.public_origin)
            or not origin.hostname
            or origin.port == 0
            or (not self.secure and not self.loopback)
        ):
            raise ValueError("PUBLIC_ORIGIN must be an HTTPS origin or HTTP loopback origin.")

    @property
    def secure(self):
        return self.public_origin.startswith("https://")

    @property
    def loopback(self):
        return urlsplit(self.public_origin).hostname in {"localhost", "127.0.0.1", "::1"}

    @property
    def bearer_enabled(self):
        return self.allow_local_bearer and self.loopback and self.jwt_issuer != "github"

    @property
    def oauth_enabled(self):
        return bool(
            not self.email_enabled
            and self.github_client_id
            and self.github_client_secret
            and self.github_allowed_user_ids
            and self.hmac_key
        )

    @property
    def email_enabled(self):
        return bool(self.email_auth_url)

    @property
    def email_owner_prefix(self):
        return f"email:{urlsplit(self.email_auth_url).hostname}:"

    @classmethod
    def from_env(cls):
        return cls(
            os.getenv("DATABASE_URL", ""),
            os.getenv("JWT_SECRET", ""),
            os.getenv("HMAC_KEY", ""),
            tuple(
                h.strip().lower() for h in os.getenv("STAGING_HOSTS", "").split(",") if h.strip()
            ),
            os.getenv("JWT_ISSUER", "automation"),
            os.getenv("JWT_AUDIENCE", "automation-web"),
            os.getenv("PUBLIC_ORIGIN", "http://127.0.0.1:3030").rstrip("/"),
            os.getenv("GITHUB_CLIENT_ID", "").strip(),
            os.getenv("GITHUB_CLIENT_SECRET", "").strip(),
            frozenset(
                int(i) for i in os.getenv("GITHUB_ALLOWED_USER_IDS", "").split(",") if i.strip()
            ),
            os.getenv("ALLOW_LOCAL_BEARER") == "1",
            os.getenv("GITHUB_APP_ENABLED") == "1",
            os.getenv("GITHUB_APP_SLUG", "").strip(),
            os.getenv("GITHUB_WEBHOOK_SECRET", ""),
            local_demo=os.getenv("LOCAL_DEMO") == "1",
            email_auth_url=os.getenv("EMAIL_AUTH_URL", "").strip().rstrip("/"),
            email_auth_key=os.getenv("EMAIL_AUTH_KEY", "").strip(),
            email_auth_local=os.getenv("EMAIL_AUTH_LOCAL") == "1",
            email_allowed=frozenset(
                value.strip().lower()
                for value in os.getenv("EMAIL_ALLOWED_USERS", "").split(",")
                if value.strip()
            ),
        )

    def owner(self, authorization: str | None):
        if not self.bearer_enabled:
            raise Failure("unauthenticated", "Sign in with GitHub.")
        if not self.jwt_secret or not self.hmac_key or not self.database_url:
            raise Failure("unavailable", "App configuration is incomplete.")
        scheme, _, token = (authorization or "").partition(" ")
        try:
            if scheme.lower() == "bearer" and token:
                claims = jwt.decode(
                    token,
                    self.jwt_secret,
                    algorithms=["HS256"],
                    issuer=self.jwt_issuer,
                    audience=self.jwt_audience,
                    options={"require": ["exp", "iss", "aud", "sub"]},
                )
                subject = claims["sub"]
                if isinstance(subject, str) and subject.strip() and "\0" not in subject:
                    return f"{self.jwt_issuer}:{subject}"
        except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
            pass
        raise Failure("unauthenticated", "Sign in with a valid application token.")

    def digest(self, data) -> bytes:
        payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        return hmac.digest(self.hmac_key.encode(), payload, "sha256")

    def cursor(self, owner, collection, last):
        body = [last["created_at"].isoformat(), str(last["id"])]
        mac = self.digest(["cursor", owner, collection, body])
        return urlsafe_b64encode(mac + json.dumps(body).encode()).decode()

    def position(self, owner, collection, cursor):
        if cursor is None:
            return None
        try:
            data = b64decode(cursor, altchars=b"-_", validate=True)
            mac, body = data[:32], json.loads(data[32:])
            if hmac.compare_digest(mac, self.digest(["cursor", owner, collection, body])):
                return datetime.fromisoformat(body[0]), UUID(body[1])
        except (ValueError, TypeError, RecursionError):
            pass
        raise Failure("invalid_input", "Invalid pagination cursor.")
