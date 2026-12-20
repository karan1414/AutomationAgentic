"""Single-host encrypted vault. Only the API and trusted worker mount this volume."""

import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken

from packages.core import Failure


class FileVault:
    def __init__(self, root=None, key=None):
        self.root = Path(root or os.environ.get("VAULT_DIR", ".local/vault"))
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cipher = Fernet(key or os.environ["VAULT_KEY"])

    def put(self, credentials):
        ref = str(uuid4())
        path = self.root / ref
        data = self.cipher.encrypt(json.dumps(credentials).encode())
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return ref

    def get(self, ref):
        try:
            return json.loads(self.cipher.decrypt((self.root / str(UUID(ref))).read_bytes()))
        except (OSError, ValueError, InvalidToken):
            raise Failure("access_denied", "Replace the project's credentials.") from None

    def delete(self, ref):
        (self.root / str(UUID(ref))).unlink(missing_ok=True)
