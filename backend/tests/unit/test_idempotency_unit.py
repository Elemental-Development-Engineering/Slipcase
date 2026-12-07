from __future__ import annotations

import pytest

from accession.errors import AppError
from accession.services import idempotency
from accession.services.search_index import build_match_query


def test_fingerprint_is_canonical_and_ignores_dry_run() -> None:
    a = idempotency.fingerprint(
        method="post",
        route="/r",
        path_params={},
        body={"b": 1, "a": [1, 2]},
        query={"dry_run": "true"},
    )
    b = idempotency.fingerprint(
        method="POST", route="/r", path_params={}, body={"a": [1, 2], "b": 1}, query={}
    )
    assert a == b
    c = idempotency.fingerprint(
        method="POST", route="/r", path_params={}, body={"a": [2, 1], "b": 1}, query={}
    )
    assert c != a
    d = idempotency.fingerprint(
        method="POST",
        route="/r",
        path_params={},
        body={"a": [1, 2], "b": 1},
        query={"review_fallback": "proposal"},
    )
    assert d != a


@pytest.mark.parametrize("key", ["k", "x" * 200, "2c0f6f0e-holding-add-001", "!~"])
def test_valid_keys(key: str) -> None:
    assert idempotency.validate_key(key) == key


@pytest.mark.parametrize("key", ["", "x" * 201, "has space", "tab\t", "é"])
def test_invalid_keys(key: str) -> None:
    with pytest.raises(AppError) as exc:
        idempotency.validate_key(key)
    assert exc.value.details["errors"][0]["code"] == "invalid_idempotency_key"


def test_hash_key_is_sha256_hex() -> None:
    assert len(idempotency.hash_key("abc")) == 64


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("lantern keeper", '"lantern"* "keeper"*'),
        ('a OR b NEAR(c) "d" -e *f g:h', '"a"* "OR"* "b"* "NEAR"* "c"* "d"* "e"* "f"* "g"* "h"*'),
        ("  ", None),
        ("!!!", None),
        ("Café", '"Café"*'),
    ],
)
def test_build_match_query_quotes_every_token(q: str, expected: str | None) -> None:
    assert build_match_query(q) == expected
