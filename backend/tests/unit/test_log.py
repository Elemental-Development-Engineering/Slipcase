from __future__ import annotations

import json
import logging

import pytest

from slipcase.log import JsonFormatter, actor_label_var, request_id_var, scrub

TOKEN = "slp_abcdefgh1234_" + "A" * 43

CORPUS = [
    (f"token {TOKEN} used", TOKEN),
    ("Authorization: Bearer abc.def-ghi", "abc.def-ghi"),
    ("bearer xyz123", "xyz123"),
    ("url?api_key=SECRETVALUE&x=1", "SECRETVALUE"),
    ("password=hunter2hunter2", "hunter2hunter2"),
    ("token=opaque-token-value", "opaque-token-value"),
    ('{"password": "two words"}', "two words"),
    ('{"api_key":"key-here"}', "key-here"),
    (json.dumps({"secret": 'quote"inside'}), "inside"),
    ("token eyJtest.eyJdata.sig_test", "eyJtest"),
    ("secret=s3cr3t", "s3cr3t"),
    ("setup code 7KQ2-M9XA-4VTD in text", "7KQ2-M9XA-4VTD"),
]


@pytest.mark.parametrize(("text", "secret"), CORPUS)
def test_scrubber_masks_corpus(text: str, secret: str) -> None:
    assert secret not in scrub(text)


def test_setup_code_allowed_only_for_banner() -> None:
    assert "7KQ2-M9XA-4VTD" in scrub("code 7KQ2-M9XA-4VTD", allow_setup_code=True)


def _record(msg: str, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, msg, None, None)
    for k, v in extra.items():
        setattr(record, k, v)
    return record


def test_formatter_emits_json_with_context_and_allowlisted_extras() -> None:
    rid = request_id_var.set("req_1")
    label = actor_label_var.set("user:ada")
    try:
        line = JsonFormatter().format(
            _record(
                f"hello {TOKEN}",
                route="/api/v1/works/{id}",
                status=200,
                body="SHOULD NOT APPEAR",
                path_params={"id": "x"},
            )
        )
    finally:
        request_id_var.reset(rid)
        actor_label_var.reset(label)
    data = json.loads(line)
    assert data["request_id"] == "req_1"
    assert data["actor_label"] == "user:ada"
    assert data["route"] == "/api/v1/works/{id}"
    assert data["status"] == 200
    assert data["level"] == "info"
    assert data["ts"].endswith("Z")
    assert "body" not in data
    assert TOKEN not in line


def test_formatter_scrubs_exceptions() -> None:
    try:
        raise ValueError(f"bad Bearer {TOKEN}")
    except ValueError:
        import sys

        record = _record("boom")
        record.exc_info = sys.exc_info()
    line = JsonFormatter().format(record)
    assert TOKEN not in line
    assert "ValueError" in line


@pytest.mark.parametrize("level", ["error", "critical"])
def test_setup_code_banner_ignores_log_level(
    level: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """R1-20: the banner is the only way to read the setup code, so LOG_LEVEL cannot hide it."""
    from slipcase.log import configure_logging
    from slipcase.security.setup_code import SetupCode

    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    try:
        configure_logging(level)
        logging.getLogger("slipcase.setup").warning("ordinary warning is filtered")
        code = SetupCode().issue_and_announce()
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
    assert [line["event"] for line in lines] == ["setup.code_issued"]
    assert code in lines[0]["msg"]
    # The installer and scripts/install_smoke.sh grep this exact substring.
    assert f"SLIPCASE SETUP CODE: {code}" in lines[0]["msg"]
    # The setup link the person can open instead (the code travels in the URL fragment).
    assert f"/setup#code={code}" in lines[0]["msg"]
    assert "—" not in lines[0]["msg"]
    assert lines[0]["level"] == "warning"
    assert lines[0]["logger"] == "slipcase.setup"


def test_setup_link_is_masked_outside_the_banner() -> None:
    assert scrub("GET /setup#code=HH3R-WZE5-WSM3") == "GET /setup#code=[REDACTED-CODE]"


def test_scrub_keeps_uuids_intact_but_masks_setup_codes() -> None:
    uuid = "724990ad-57b4-4c21-b156-a6353869b572"
    upper = uuid.upper()
    assert scrub(f"path /tmp/{uuid}/x") == f"path /tmp/{uuid}/x"
    assert scrub(f"id={upper}") == f"id={upper}"
    assert scrub("code HH3R-WZE5-WSM3 used") == "code [REDACTED-CODE] used"
    assert scrub("code hh3r-wze5-wsm3") == "code [REDACTED-CODE]"
    assert scrub('{"setup_code":"HH3R-WZE5-WSM3"}') == '{"setup_code":"[REDACTED-CODE]"}'


@pytest.mark.parametrize("level", ["info", "debug"])
def test_httpx_request_lines_never_reach_the_log(
    level: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """R1-27: httpx logs each request URL (ISBNs, search text) at INFO; keep it out."""
    import httpx

    from slipcase.log import configure_logging

    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    saved = {n: logging.getLogger(n).level for n in ("httpx", "httpcore")}
    try:
        configure_logging(level)
        transport = httpx.MockTransport(lambda _r: httpx.Response(200, json={}))
        with httpx.Client(transport=transport) as client:
            client.get("https://openlibrary.org/search.json", params={"title": "Secret Title"})
        logging.getLogger("slipcase.test").info("still logged")
        out = capsys.readouterr().out
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        for name, value in saved.items():
            logging.getLogger(name).setLevel(value)
    assert "still logged" in out
    assert "Secret" not in out and "openlibrary.org" not in out
