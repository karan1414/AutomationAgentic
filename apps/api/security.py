"""App identity and request integrity are separate from project integration credentials."""

import hmac
import json
import os
from base64 import b64decode, urlsafe_b64encode
from dataclasses import dataclass
from datetime import datetime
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
        )

    def owner(self, authorization: str | None):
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
