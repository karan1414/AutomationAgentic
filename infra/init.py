"""Bootstrap once; never replace an existing vault key or database password."""

import base64
import os
import secrets
from pathlib import Path

path = Path(".env")
if not path.exists():
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        values = {
            name: secrets.token_hex(32)
            for name in (
                "JWT_SECRET",
                "HMAC_KEY",
                "DB_PASSWORD",
                "DB_APP_PASSWORD",
                "GITHUB_WEBHOOK_SECRET",
            )
        }
        values["VAULT_KEY"] = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        values["STAGING_HOSTS"] = ""
        for line in Path(".env.example").read_text().splitlines():
            name = line.partition("=")[0]
            print(f"{name}={values[name]}" if name in values else line, file=f)
        if Path("/var/run/docker.sock").exists() and os.uname().sysname == "Linux":
            print("DOCKER_GID=" + str(Path("/var/run/docker.sock").stat().st_gid), file=f)
    print("Generated .env. Configure GitHub, STAGING_HOSTS and your Hermes model before live use.")
