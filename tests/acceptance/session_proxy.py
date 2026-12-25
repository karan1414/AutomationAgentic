"""Local HTTPS smoke API. Only the outbound GitHub HTTP exchange is scripted."""

import os
import secrets

import uvicorn
from cryptography.fernet import Fernet

from apps.api.main import Settings, create_app
from packages.github.app import GitHubApp
from packages.github.test_app import USER_ID, RemoteApp
from packages.github.test_github import FakeRemote
from packages.store import Store

if __name__ == "__main__":
    os.environ["VAULT_KEY"] = Fernet.generate_key().decode()
    store = Store(os.environ["TEST_DATABASE_URL"])
    provider = RemoteApp(FakeRemote())
    app = create_app(
        Settings(
            store.dsn,
            "",
            secrets.token_hex(32),
            ("staging.example.org",),
            public_origin="https://127.0.0.1:3943",
            github_client_id="fixture",
            github_client_secret=secrets.token_urlsafe(),
            github_allowed_user_ids=frozenset({USER_ID}),
            github_app_enabled=True,
            github_app_slug="fixture",
            github_webhook_secret=secrets.token_urlsafe(),
        ),
        github_app=GitHubApp(store, transport=provider.transport),
        oauth_transport=provider.transport,
    )
    uvicorn.run(app, host="127.0.0.1", port=3941, access_log=False)
