"""Container healthcheck: ``python -m accession.healthcheck`` (plan §13.1).

GETs ``/healthz`` on ``127.0.0.1:$PORT`` (default 8080) over HTTPS when ``TLS_CERT_FILE`` and
``TLS_KEY_FILE`` are both set, else HTTP. Certificate verification is off because the request
never leaves loopback. Exit status 0 when the app answers ``200 {"status": "ok"}``, 1 otherwise.
Standard library only, so it stays cheap to run every 30 seconds.
"""

from __future__ import annotations

import http.client
import json
import os
import ssl
import sys

TIMEOUT_SECONDS = 4.0


def _port() -> int:
    raw = os.environ.get("PORT", "").strip() or "8080"
    port = int(raw)
    if not 1 <= port <= 65535:
        raise ValueError(raw)
    return port


def check(port: int | None = None, *, tls: bool | None = None, host: str = "127.0.0.1") -> bool:
    port = _port() if port is None else port
    if tls is None:
        tls = bool(os.environ.get("TLS_CERT_FILE", "").strip()) and bool(
            os.environ.get("TLS_KEY_FILE", "").strip()
        )
    conn: http.client.HTTPConnection
    if tls:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # loopback only
        conn = http.client.HTTPSConnection(host, port, timeout=TIMEOUT_SECONDS, context=context)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=TIMEOUT_SECONDS)
    try:
        conn.request(
            "GET",
            "/healthz",
            headers={"Host": f"{host}:{port}", "User-Agent": "accession-healthcheck"},
        )
        response = conn.getresponse()
        body = response.read(4096)
        return response.status == 200 and json.loads(body).get("status") == "ok"
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def main() -> int:
    try:
        ok = check()
    except ValueError:
        print("healthcheck: invalid PORT", file=sys.stderr)
        return 1
    if not ok:
        print("healthcheck: /healthz did not answer ok", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
