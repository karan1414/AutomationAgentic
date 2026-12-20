"""Bootstrap once; never replace an existing vault key or database password."""

import base64
import os
from pathlib import Path
import secrets

path = Path(".env")
if not path.exists():
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        for name in ["JWT_SECRET", "HMAC_KEY", "DB_PASSWORD", "DB_APP_PASSWORD"]:
            print(f"{name}={secrets.token_hex(32)}", file=f)
        print("VAULT_KEY=" + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(), file=f)
        print(
            "STAGING_HOSTS=\nHERMES_MODEL=\nHERMES_API_KEY=\nHERMES_BASE_URL=https://api.openai.com/v1",
            file=f,
        )
        if Path("/var/run/docker.sock").exists() and os.uname().sysname == "Linux":
            print("DOCKER_GID=" + str(Path("/var/run/docker.sock").stat().st_gid), file=f)
    print("Generated .env. Configure STAGING_HOSTS and your Hermes model before live use.")
