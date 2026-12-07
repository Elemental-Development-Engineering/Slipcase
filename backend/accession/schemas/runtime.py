"""Runtime route shapes (api-contract §8.2) and Settings (§7, ADR-0010)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StrictBool, StringConstraints

from accession.schemas.ai import AiSettingView
from accession.schemas.common import DryRunFields, WarningModel, WriteModel

__all__ = [
    "BoolSetting",
    "ConnectionResponse",
    "HealthResponse",
    "HostListSetting",
    "ProviderCredentialPut",
    "ProviderPatch",
    "ProviderSetting",
    "ReadyChecks",
    "ReadyResponse",
    "SettingsPatch",
    "SettingsResponse",
    "SettingsUpdateResponse",
    "StringSetting",
    "VersionResponse",
]


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadyChecks(BaseModel):
    database: str
    schema_: str = Field(alias="schema", serialization_alias="schema")
    storage: str


class ReadyResponse(BaseModel):
    status: Literal["ready"] = "ready"
    checks: ReadyChecks


class VersionResponse(BaseModel):
    app_version: str
    api_version: Literal["1"] = "1"
    schema_revision: str | None


class ConnectionResponse(BaseModel):
    """How this server can be reached securely (api-contract §8.2, ADR-0014). Public and
    non-sensitive: the browser uses it to offer the secure address for live scanning."""

    auto_https: bool = Field(
        description="True while the automatic HTTPS listener (self-signed certificate) is "
        "serving. False when AUTO_HTTPS is off, when the operator supplies TLS_CERT_FILE/"
        "TLS_KEY_FILE (the main port is HTTPS then), or when the listener could not start."
    )
    https_port: int | None = Field(
        description="The port of the secure address, https://<the host you used>:<port>: "
        "PUBLISHED_HTTPS_PORT, else HTTPS_PORT. null when auto_https is false."
    )


SettingSource = Literal["env", "database", "default", "unset"]


class StringSetting(BaseModel):
    value: str | None
    source: SettingSource
    read_only: bool = Field(description="True when an environment variable sets this value.")
    env_var: str


class BoolSetting(BaseModel):
    value: bool
    source: SettingSource
    read_only: bool
    env_var: str


class HostListSetting(BaseModel):
    """Settings → Other addresses: extra host names the app answers to (security.md §5)."""

    value: list[str] = Field(
        description="Host names or IP addresses saved in Settings (editable), normalised: "
        "lower case, no port, IPv6 in brackets. Each works on any port."
    )
    source: Literal["database", "default"]
    env_value: list[str] = Field(
        description="Hosts from the ALLOWED_HOSTS environment variable (read-only). "
        "The allowlist is both lists together."
    )
    env_var: str
    https_hosts: list[str] = Field(
        description="The valid HTTPS_HOSTS entries (read-only): the names in the built-in "
        "certificate, normalised like `value`. They are always accepted, like ALLOWED_HOSTS."
    )


class ProviderSetting(BaseModel):
    """One registered metadata provider (api-contract §8.24)."""

    name: str
    display_name: str
    media_types: list[str]
    enabled: bool = Field(
        description="Whether the provider is switched on: PROVIDERS_ENABLED when set, else "
        "the stored providers.<name>.enabled value, else false."
    )
    source: SettingSource
    read_only: bool = Field(description="True when PROVIDERS_ENABLED is set (it locks the list).")
    env_var: str
    credentials_required: bool
    credentials_env: str | None = Field(
        description="Name of the environment variable the provider reads its credential from "
        "(TMDB_API_KEY); null when it needs none. Never the value."
    )
    credentials_configured: bool = Field(
        description="Whether every credential the provider needs is set. Never the value."
    )
    credentials_source: Literal["env", "settings"] | None = Field(
        description="Where the credential comes from: env (the credentials_env variable; "
        "read-only here) or settings (saved with PUT .../credential; can be replaced or "
        "removed). Null when none is configured or none is needed. Never the value."
    )
    usable: bool = Field(description="Enabled and credentials configured: it will be asked.")
    reason: Literal["not_enabled", "missing_credentials"] | None = Field(
        description="Why it is not usable."
    )
    attribution: str
    terms_url: str


class SettingsResponse(BaseModel):
    base_url: StringSetting
    timezone: StringSetting
    mcp_enabled: BoolSetting
    ai_enabled: BoolSetting
    allowed_hosts: HostListSetting = Field(
        description="Other addresses the app answers to, besides the base URL host, loopback "
        "and private IP addresses (which always work)."
    )
    ai: AiSettingView = Field(
        description="Effective AI-assist configuration (M7, environment-only, read-only). "
        "Never the API key: only whether one is configured."
    )
    providers: list[ProviderSetting] = Field(
        description="Registered metadata providers, by name (Open Library, TMDB)."
    )
    first_run_exemption: bool = Field(
        description="Always false here: the first-run Host exemption (allowlist not enforced) "
        "lasts only until the instance is claimed, and Settings needs a signed-in admin."
    )


class SettingsUpdateResponse(SettingsResponse, DryRunFields):
    warnings: list[WarningModel] = Field(default_factory=list)


class ProviderCredentialPut(WriteModel):
    """``PUT /api/v1/settings/providers/{name}/credential``: the provider's key (write-only)."""

    api_key: str = Field(
        max_length=4096,
        description="TMDB: the API key (v3, 32 hex characters) or API Read Access Token (v4). "
        "Surrounding whitespace is ignored. Never returned by any route.",
    )


class ProviderPatch(WriteModel):
    enabled: StrictBool = Field(description="true or false; null is rejected.")


class SettingsPatch(WriteModel):
    """Merge-patch of household settings: ``base_url``, ``timezone`` (M1), ``mcp_enabled``
    (M2; api-contract §8.24) and ``allowed_hosts``. An environment variable makes its setting
    read-only (``ALLOWED_HOSTS`` is merged with ``allowed_hosts`` instead)."""

    base_url: str | None = Field(
        default=None,
        max_length=500,
        description="http(s) origin. Must match the request origin unless confirm_origin_change.",
    )
    timezone: str | None = Field(default=None, max_length=64)
    mcp_enabled: bool | None = Field(
        default=None,
        strict=True,
        description="Serve /mcp (D30). Read-only when MCP_ENABLED is set; null is rejected.",
    )
    providers: dict[str, ProviderPatch] | None = Field(
        default=None,
        max_length=20,
        description="Per provider name: {enabled}. An unknown name is 422 unknown_provider; "
        "read-only (setting_read_only) while PROVIDERS_ENABLED is set.",
    )
    allowed_hosts: list[Annotated[str, StringConstraints(max_length=253)]] | None = Field(
        default=None,
        max_length=32,
        description="Settings → Other addresses: the whole list of extra host names or IP "
        "addresses (no scheme, port, path or wildcard; at most 32). Replaces the stored list; "
        "[] clears it; null is rejected. ALLOWED_HOSTS entries are kept separately and always "
        "apply. A bad entry is 422 invalid_host at loc [body, allowed_hosts, index].",
    )
    confirm_origin_change: bool = False
