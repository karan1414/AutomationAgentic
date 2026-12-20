"""Network inputs, including the distinction between an omitted field and explicit null."""

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from packages.core import Failure
from packages.core.profiles import profiles

PROFILE = {"profile": "managed-playwright", "browser": "chromium"}
SECRET = re.compile(
    r"(?i)(github_pat_[\w]+|gh[pousr]_[\w]{12,}|sk-[\w-]{15,}|-----BEGIN [^\n]*PRIVATE KEY-----"
    r"|\bBearer\s+\S{10,}|\b(?:password|access_token|github_token|api[_ -]?key)\s*[:=]\s*\S+)"
)
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    @model_validator(mode="before")
    @classmethod
    def present_values(cls, data):
        if isinstance(data, dict):
            for value in data.values():
                if value is None or (isinstance(value, str) and "\0" in value):
                    raise ValueError("Invalid value")
        return data


class Credentials(Input):
    github_token: Text = Field(repr=False)
    username: Text | None = Field(default=None, repr=False)
    password: Text | None = Field(default=None, repr=False)
    mcp_token: Text | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def check_pair(self):
        if bool(self.username) != bool(self.password):
            raise ValueError("Both staging credentials are required")
        if any(ch.isspace() for ch in self.github_token):
            raise ValueError("Invalid token")
        return self


class Mcp(Input):
    profile: Text
    browser: Text = "chromium"


class Project(Input):
    name: Text = Field(max_length=100)
    repository_url: str = Field(pattern=r"^https://github[.]com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    staging_url: Text
    base_branch: Text | None = None
    provider: Text
    language: Text
    credentials: Credentials
    mcp_config: Mcp = Field(default_factory=lambda: Mcp(**PROFILE))

    def check(self, staging_hosts):
        if (self.provider, self.language) != ("playwright", "typescript"):
            raise Failure("unsupported_stack", "Select Playwright and TypeScript.")
        if self.mcp_config.model_dump() not in profiles():
            raise Failure("invalid_mcp", "Choose a supported MCP profile.")
        try:
            url = urlsplit(self.staging_url)
            allowed = (
                self.staging_url.startswith("https://")
                and url.hostname in staging_hosts
                and url.port in (None, 443)
                and url.username is None
                and not url.query
                and not url.fragment
                and "\\" not in self.staging_url
                and not any(c.isspace() or ord(c) < 32 for c in self.staging_url)
            )
        except ValueError:
            allowed = False
        if not allowed:
            raise Failure("invalid_input", "Use an approved HTTPS staging URL without credentials.")
        if any(part in (".", "..") for part in self.repository_url.split("/")[-2:]):
            raise Failure("invalid_input", "Invalid repository.")


class Approval(Input):
    rules: Text = Field(max_length=50_000)


class Analysis(Input):
    kind: Literal["analysis"]


class Generation(Input):
    kind: Literal["generation"]
    input_type: Literal["test_case", "feature"]
    input_text: Text = Field(max_length=100_000)
