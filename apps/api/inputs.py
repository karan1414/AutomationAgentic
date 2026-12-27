"""Network inputs, including the distinction between an omitted field and explicit null."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from packages.core import Failure
from packages.core.profiles import approved_staging, profiles
from packages.runtime.model import ModelConnection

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
        if not approved_staging(self.staging_url, staging_hosts):
            raise Failure("invalid_input", "Use an approved HTTPS staging URL without credentials.")


class GitHubToken(Input):
    github_token: Text = Field(repr=False, max_length=4096)

    @model_validator(mode="after")
    def token_format(self):
        if not self.github_token.isascii() or any(c.isspace() for c in self.github_token):
            raise ValueError("Invalid GitHub token")
        return self


class HostedProject(GitHubToken):
    name: Text = Field(max_length=100)
    repository_url: str = Field(
        max_length=220, pattern=r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
    )
    base_branch: Text | None = Field(default=None, max_length=255)
    ai: ModelConnection


class Approval(Input):
    rules: Text = Field(max_length=50_000)


class Analysis(Input):
    kind: Literal["analysis"]


class Generation(Input):
    kind: Literal["generation"]
    input_type: Literal["test_case", "feature"]
    input_text: Text = Field(max_length=100_000)


class PublishBatch(Input):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    retry_of: str | None = Field(default=None, pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


class BatchFile(Input):
    name: str = Field(max_length=128, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_. -]*\.(?:[Ff][Ee][Aa][Tt][Uu][Rr][Ee]|[Tt][Xx][Tt])$")
    text: Text = Field(max_length=100_000, repr=False)


class TestAccount(Input):
    username: Text = Field(max_length=256, repr=False)
    password: Text = Field(max_length=1024, repr=False)


class BatchRequest(Input):
    framework_version: int = Field(ge=1, le=2**31 - 1)
    staging_url: Text = Field(max_length=2048, repr=False)
    credentials: TestAccount | None = Field(default=None, repr=False)
    files: list[BatchFile] = Field(min_length=1, max_length=5, repr=False)

    @model_validator(mode="after")
    def validate_files(self):
        names = {item.name.lower() for item in self.files}
        if len(names) != len(self.files):
            raise ValueError("Duplicate file names")
        if any(not item.text.removeprefix("\ufeff").strip() for item in self.files):
            raise ValueError("Empty file")
        if sum(len(item.text.encode("utf8")) for item in self.files) > 200_000:
            raise ValueError("Batch size exceeded")
        return self
