"""Only the operator can register additional Playwright MCP servers."""

import os
import re
from urllib.parse import urlsplit

from packages.core import Failure

DEFAULT = "managed-playwright"


def endpoints():
    # Comma-separated profile=https://host/path. Never expose URLs in the API.
    registry = {DEFAULT: None}
    for entry in os.getenv("MCP_SERVERS", "").split(","):
        if not entry.strip():
            continue
        name, _, endpoint = entry.strip().partition("=")
        parsed = urlsplit(endpoint)
        if (
            not re.fullmatch("[a-z0-9-]{1,64}", name)
            or name in registry
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.port not in (None, 443)
            or parsed.query
            or parsed.fragment
            or any(c.isspace() or c == "\\" for c in endpoint)
        ):
            raise Failure("invalid_mcp", "Invalid server registry.")
        registry[name] = endpoint
    return registry


def profiles():
    return [{"profile": name, "browser": "chromium"} for name in endpoints()]


def approved_staging(url, hosts):
    try:
        parsed = urlsplit(url)
        return (
            url.startswith("https://")
            and parsed.hostname in hosts
            and parsed.port in (None, 443)
            and parsed.username is None
            and not parsed.query
            and not parsed.fragment
            and "\\" not in url
            and not any(c.isspace() or ord(c) < 32 for c in url)
        )
    except ValueError:
        return False
