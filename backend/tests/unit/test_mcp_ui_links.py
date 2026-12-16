"""Unit tests for MCP ui_url fallback origin validation and URL absolutization."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from slipcase.config import Settings
from slipcase.db.models import User
from slipcase.db.session import Database
from slipcase.mcp.context import validated_request_base_url
from slipcase.mcp.results import absolutize_ui_urls
from slipcase.services.app_settings import store_setting


def _scope(
    host: str | None,
    *,
    scheme: str = "http",
    request_https: bool = False,
) -> dict[str, Any]:
    headers = [(b"host", host.encode("latin-1"))] if host is not None else []
    state: dict[str, Any] = {"request_https": True} if request_https else {}
    return {"type": "http", "scheme": scheme, "headers": headers, "state": state}


def _seed_user(db: Database) -> None:
    with db.write() as session:
        session.add(
            User(
                id="00000000-0000-4000-8000-000000000001",
                username="admin",
                display_name="Admin",
                password_hash="x",
                role="admin",
                can_review=False,
                is_active=True,
                created_at="2026-12-16T00:00:00Z",
                updated_at="2026-12-16T00:00:00Z",
            )
        )


def test_absolutize_ui_urls_handles_nested_and_unsafe_values() -> None:
    payload = {
        "ui_url": "/works/w1",
        "items": [
            {"ui_url": "/releases/r1"},
            {"ui_url": "https://already.example/holdings/h1"},
            {"ui_url": "//evil.example/protocol-relative"},
            {"ui_url": "javascript:alert(1)"},
        ],
    }
    out = absolutize_ui_urls(payload, "https://catalog.lan:8443")
    assert out["ui_url"] == "https://catalog.lan:8443/works/w1"
    assert out["items"][0]["ui_url"] == "https://catalog.lan:8443/releases/r1"
    assert out["items"][1]["ui_url"] == "https://already.example/holdings/h1"
    assert out["items"][2]["ui_url"] == "//evil.example/protocol-relative"
    assert out["items"][3]["ui_url"] == "javascript:alert(1)"

    already = {"ui_url": "https://already.example/works/w1", "nested": [{"id": "1"}]}
    assert absolutize_ui_urls(already, "https://catalog.lan:8443") is already


def test_validated_request_base_url_deployments_and_guards(db: Database, tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path,
        backup_dir=tmp_path / "backups",
        allowed_hosts=("slipcase.tailnet.ts.net", "192.168.1.50"),
    )
    # Unclaimed instance (no users): never derive fallback origin
    with db.read() as session:
        assert validated_request_base_url(_scope("127.0.0.1:18100"), settings, session) is None

    _seed_user(db)

    with db.read() as session:
        # Loopback and explicitly configured ALLOWED_HOSTS (LAN IP or Tailscale hostname) work
        assert (
            validated_request_base_url(_scope("127.0.0.1:18100"), settings, session)
            == "http://127.0.0.1:18100"
        )
        assert (
            validated_request_base_url(_scope("192.168.1.50:8080"), settings, session)
            == "http://192.168.1.50:8080"
        )
        assert (
            validated_request_base_url(
                _scope("Slipcase.Tailnet.TS.Net:443", scheme="http", request_https=True),
                settings,
                session,
            )
            == "https://slipcase.tailnet.ts.net"
        )

        # Unconfigured private IPs/ports (allowed by HostPolicy, NOT trusted for links) -> None
        assert validated_request_base_url(_scope("192.168.1.99:9999"), settings, session) is None
        assert validated_request_base_url(_scope("10.0.0.5:8080"), settings, session) is None
        assert validated_request_base_url(_scope("100.64.0.1:8080"), settings, session) is None
        assert validated_request_base_url(_scope("127.0.0.1:0"), settings, session) is None

        # Disallowed host, missing host, and unsafe scheme are refused -> None
        assert validated_request_base_url(_scope("evil.example"), settings, session) is None
        assert validated_request_base_url(_scope(None), settings, session) is None
        assert (
            validated_request_base_url(
                _scope("127.0.0.1:18100", scheme="javascript"), settings, session
            )
            is None
        )

    # Stored base_url disables request fallback (canonical URL wins)
    with db.write() as session:
        store_setting(
            session,
            "base_url",
            "https://household.example",
            actor_label="system:test",
            now="2026-12-16T00:00:00Z",
        )
    with db.read() as session:
        assert validated_request_base_url(_scope("127.0.0.1:18100"), settings, session) is None
