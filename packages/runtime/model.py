"""Project AI configuration. URLs are derived from the selected provider."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    provider: Literal["openai", "azure_openai"]
    model: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    api_key: str = Field(min_length=1, max_length=4096, repr=False, pattern=r"^[!-~]+$")
    endpoint: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def check_endpoint(self):
        if self.provider == "azure_openai":
            if not re.fullmatch(r"https://[a-z0-9-]+\.openai\.azure\.com/?", self.endpoint or ""):
                raise ValueError("Enter the Azure OpenAI HTTPS resource URL.")
        elif self.endpoint is not None:
            raise ValueError("OpenAI uses its default endpoint.")
        return self

    def environment(self):
        base = (
            self.endpoint.rstrip("/") + "/openai/v1"
            if self.provider == "azure_openai"
            else "https://api.openai.com/v1"
        )
        return {
            "HERMES_API_KEY": self.api_key,
            "HERMES_MODEL": self.model,
            "HERMES_BASE_URL": base,
        }
