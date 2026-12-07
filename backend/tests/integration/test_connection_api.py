"""``GET /api/v1/connection`` (api-contract §8.2, ADR-0014)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.security.auto_tls import AutoHttpsStatus, ensure_certificate

URL = "/api/v1/connection"


def test_off_until_the_listener_serves(client: TestClient) -> None:
    r = client.get(URL)
    assert r.status_code == 200
    assert r.json() == {"auto_https": False, "https_port": None}


def test_reports_the_published_port_without_authentication(
    app: FastAPI, client: TestClient, tmp_path: Path
) -> None:
    (tmp_path / "d").mkdir()
    cert = ensure_certificate(tmp_path / "d", (), now=datetime.now(UTC))
    app.state.auto_https = AutoHttpsStatus(port=8443, published_port=18443, certificate=cert)
    r = client.get(URL)
    assert r.status_code == 200
    assert r.json() == {"auto_https": True, "https_port": 18443}
    assert "fingerprint" not in r.text  # nothing about the certificate is served here
