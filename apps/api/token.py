"""Issue a one-hour app token for a local operator. Run on the trusted API host."""

import argparse
from datetime import UTC, datetime, timedelta

import jwt

from .security import Settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("subject", help="Owner identity (use the same value to reopen projects)")
    args = parser.parse_args()
    settings = Settings.from_env()
    if not settings.bearer_enabled:
        parser.error("Local tokens require a loopback PUBLIC_ORIGIN and ALLOW_LOCAL_BEARER=1.")
    if not settings.jwt_secret or not args.subject.strip():
        parser.error("Set JWT_SECRET and supply a nonempty subject.")
    now = datetime.now(UTC)
    print(
        jwt.encode(
            {
                "sub": args.subject,
                "iss": settings.jwt_issuer,
                "aud": settings.jwt_audience,
                "iat": now,
                "exp": now + timedelta(hours=1),
            },
            settings.jwt_secret,
            algorithm="HS256",
        )
    )


if __name__ == "__main__":
    main()
