"""Supabase Auth magic-link exchanges; provider tokens never reach the browser."""

import base64
import hashlib
from uuid import UUID

import httpx
from pydantic import Field

from .inputs import Input


class EmailLink(Input):
    email: str = Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class EmailProvider:
    def __init__(self, settings, transport=None):
        self.settings = settings
        self.transport = transport

    def request(self, path, body, params):
        with httpx.Client(
            base_url=self.settings.email_auth_url + ("" if self.settings.email_auth_local else "/auth/v1"),
            timeout=12,
            trust_env=False,
            transport=self.transport,
            headers={"apikey": self.settings.email_auth_key},
        ) as client:
            return client.post(path, params=params, json=body).raise_for_status()

    def send(self, email, verifier, callback):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        self.request(
            "/otp",
            {
                "email": email,
                "create_user": True,
                "code_challenge": challenge.decode().rstrip("="),
                "code_challenge_method": "s256",
            },
            {"redirect_to": callback},
        )

    def exchange(self, code, verifier):
        response = self.request(
            "/token", {"auth_code": code, "code_verifier": verifier}, {"grant_type": "pkce"}
        )
        user = response.json()["user"]
        if not user.get("email_confirmed_at"):
            raise ValueError("Email is not confirmed")
        return UUID(user["id"]), user["email"].lower()
