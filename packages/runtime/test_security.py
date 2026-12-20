import os
import socket
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet

from packages.core import Failure
from packages.core.profiles import endpoints, profiles
from packages.runtime.proxy import resolve
from packages.runtime.sandbox import RUNNER, sandbox
from packages.runtime.vault import FileVault


def test_sealed_credentials(tmp_path):
    vault = FileVault(tmp_path, Fernet.generate_key())
    credentials = {"github_token": "FAKE_SENTINEL_123"}
    ref = vault.put(credentials)
    assert "FAKE_SENTINEL_123" not in (tmp_path / ref).read_text()
    assert vault.get(ref) == credentials
    with pytest.raises(Failure):
        FileVault(tmp_path, Fernet.generate_key()).get(ref)
    vault.delete(ref)
    with pytest.raises(Failure):
        vault.get(ref)


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "10.100.2.5", "172.16.4.1"])
def test_proxy_denies_nonpublic_addresses(ip):
    with patch.object(socket, "getaddrinfo", return_value=[(None, None, None, None, (ip, 443))]):
        with pytest.raises(ValueError):
            resolve("app.example", ["app.example"])
    with pytest.raises(ValueError):
        resolve("outside.example", ["app.example"])


def test_profile_registry(monkeypatch):
    monkeypatch.setenv("MCP_SERVERS", "qa=https://example.org/mcp")
    assert endpoints()["qa"] == "https://example.org/mcp"
    assert profiles()[-1] == {"profile": "qa", "browser": "chromium"}
    for bad in [
        "qa=http://local",
        "qa=https://secret@host/path",
        "managed-playwright=https://host",
    ]:
        monkeypatch.setenv("MCP_SERVERS", bad)
        with pytest.raises(Failure):
            endpoints()


@pytest.mark.skipif(not os.getenv("CHECK_DOCKER"), reason="requires Docker")
def test_isolated_job():
    with sandbox(RUNNER, []) as box:
        assert (
            box.execute(
                [
                    "sh",
                    "-c",
                    'test ! -e /var/run/docker.sock && test ! -e /vault && test ! -w / && test "$(id -u)" != 0',
                ],
                cwd="/tmp",
            )
            == 0
        )
        assert (
            box.execute(["curl", "-sSf", "--max-time", "4", "https://example.org/"], cwd="/tmp")
            != 0
        )
        assert (
            box.execute(
                ["curl", "--noproxy", "*", "-sSf", "--max-time", "4", "https://example.org/"],
                cwd="/tmp",
            )
            != 0
        )
        assert box.execute(["touch", "/tmp/first-session"], cwd="/tmp") == 0
        with sandbox(RUNNER, []) as other:
            assert other.execute(["test", "!", "-e", "/tmp/first-session"], cwd="/tmp") == 0
