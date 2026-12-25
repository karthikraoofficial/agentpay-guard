"""The MCP server's settings (#242), its only configuration (#378). The package is
installed on its own, with no `core` to import, so it reads its own few settings here,
the one place in it that reads the environment, as `core/settings.py` is for the server.
It never needs the Anthropic key, database or rail settings the API checks at startup."""

from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENTPAY_MCP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # Where the AgentPay Guard API runs, e.g. http://localhost:8000.
    api_base_url: AnyHttpUrl
    # An API key with exactly the `decide` scope; the server refuses to start with any
    # other (ADR-0011). Sent only as the Bearer token, never logged.
    api_key: SecretStr
    # Each API call's timeout. A Decision answers well inside a second.
    http_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
