"""Probe the selected provider without returning its raw response."""

import httpx

from packages.core import Failure
from packages.runtime.model import ModelConnection


def check_model(connection: ModelConnection, transport=None):
    env = connection.environment()
    try:
        with httpx.Client(timeout=12, trust_env=False, transport=transport) as client:
            response = client.post(
                env["HERMES_BASE_URL"] + "/chat/completions",
                headers={"Authorization": "Bearer " + env["HERMES_API_KEY"]},
                json={
                    "model": env["HERMES_MODEL"],
                    "messages": [{"role": "user", "content": "Reply with OK."}],
                    "max_completion_tokens": 256,
                },
            )
        if response.status_code in (401, 403):
            raise Failure("ai_access_denied", "The AI provider rejected the credential.")
        if response.status_code in (400, 404, 422):
            raise Failure("ai_configuration", "Check the model or deployment and endpoint.")
        if response.status_code == 429:
            raise Failure("rate_limited", "The AI provider is rate limited.")
        response.raise_for_status()
        if not response.json()["choices"]:
            raise ValueError("No completion choices")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise Failure("ai_unavailable", "The AI provider could not be reached.") from None
