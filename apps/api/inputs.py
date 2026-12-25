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
    username: Text | None = Field(default=None, repr=False)
    password: Text | None = Field(default=None, repr=False)
    mcp_token: Text | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def check_pair(self):
        if bool(self.username) != bool(self.password):
            raise ValueError("Both staging credentials are required")
        return self


class Mcp(Input):
    profile: Text
    browser: Text = "chromium"


class Installation(Input):
    installation_id: int = Field(gt=0, le=2**53 - 1)


class Project(Installation):
    name: Text = Field(max_length=100)
    github_repo_id: int = Field(gt=0, le=2**53 - 1)
    staging_url: Text
    base_branch: Text | None = None
    provider: Text
    language: Text
    credentials: Credentials = Field(default_factory=Credentials)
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


class GitHubToken(Input):
    github_token: Text = Field(repr=False, max_length=4096)

    @model_validator(mode="after")
    def token_format(self):
        if not self.github_token.isascii() or any(c.isspace() for c in self.github_token):
            raise ValueError("Invalid GitHub token")
        return self


class Approval(Input):
    rules: Text = Field(max_length=50_000)


class Analysis(Input):
    kind: Literal["analysis"]


class Generation(Input):
    kind: Literal["generation"]
    input_type: Literal["test_case", "feature"]
    input_text: Text = Field(max_length=100_000)
