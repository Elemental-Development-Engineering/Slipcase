"""Passwords, setup code, token format and throttles (M1-04/M1-05, security.md §4.1-§4.4)."""

from __future__ import annotations

import hashlib
import re

import pytest
from argon2 import PasswordHasher

from accession.log import scrub
from accession.security import passwords
from accession.security.setup_code import CROCKFORD_ALPHABET, SetupCode, normalize_code
from accession.security.throttle import SlidingWindowLimiter, rate_limited
from accession.security.tokens import TOKEN_LENGTH, generate_token, parse_token, secret_matches

# --------------------------------------------------------------------------- passwords


def test_hash_is_argon2id_with_library_defaults() -> None:
    h = passwords.hash_password("correct horse battery staple")
    assert h.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert passwords.verify_password(h, "correct horse battery staple").ok
    assert not passwords.verify_password(h, "wrong").ok
    assert not passwords.verify_password("not-a-hash", "x").ok  # never raises


def test_rehash_flag_when_parameters_differ() -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("pw-123456789012")
    result = passwords.verify_password(weak, "pw-123456789012")
    assert result.ok and result.needs_rehash
    assert not passwords.verify_password(passwords.hash_password("x" * 12), "x" * 12).needs_rehash


@pytest.mark.parametrize(
    ("password", "code"),
    [
        ("short", "password_too_short"),
        ("x" * 11, "password_too_short"),
        ("x" * 257, "password_too_long"),
        ("adalovelace1", "password_equals_username"),
        ("ADALOVELACE1", "password_equals_username"),
    ],
)
def test_password_policy(password: str, code: str) -> None:
    errors = passwords.password_errors(password, "adalovelace1", ("body", "password"))
    assert [e.code for e in errors] == [code]


def test_password_policy_has_no_composition_rules() -> None:
    assert passwords.password_errors("aaaaaaaaaaaa", "ada", ("p",)) == []
    assert passwords.password_errors("x" * 256, "ada", ("p",)) == []


@pytest.mark.parametrize("name", ["ada", "a.b-c_d", "0day", "x" * 32])
def test_valid_usernames(name: str) -> None:
    assert passwords.username_errors(name, ("u",)) == []


@pytest.mark.parametrize("name", ["ab", "x" * 33, "_ada", "Ada", "ad a", "ada!", ""])
def test_invalid_usernames(name: str) -> None:
    assert [e.code for e in passwords.username_errors(name, ("u",))] == ["invalid_username"]


# --------------------------------------------------------------------------- setup code


def test_setup_code_format_and_entropy() -> None:
    holder = SetupCode()
    codes = {holder.issue() for _ in range(50)}
    assert len(codes) == 50
    for code in codes:
        assert re.fullmatch(
            r"[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}", code
        )
    assert len(CROCKFORD_ALPHABET) == 32  # 12 symbols x 5 bits = 60 bits


def test_setup_code_keeps_only_a_hash_and_rotates() -> None:
    holder = SetupCode()
    first = holder.issue()
    assert first not in repr(vars(holder))
    assert holder.verify(first)
    second = holder.issue()
    assert not holder.verify(first) and holder.verify(second)
    holder.discard()
    assert not holder.verify(second) and holder.consumed and not holder.active


def test_setup_code_normalisation() -> None:
    holder = SetupCode()
    code = holder.issue()
    assert holder.verify(code.lower())
    assert holder.verify(code.replace("-", ""))
    assert holder.verify(f"  {code[:4]} {code[5:9]} {code[10:]} ")
    assert normalize_code("0O1I-L000-0000") == "0011-1000-0000"
    assert normalize_code("UUUU-0000-0000") is None  # U is not Crockford
    assert normalize_code("") is None and not holder.verify("")


def test_banner_is_the_only_record_allowed_to_show_the_code() -> None:
    holder = SetupCode()
    code = holder.issue()
    assert code not in scrub(f"echo {code}")
    assert code in scrub(f"banner {code}", allow_setup_code=True)


# --------------------------------------------------------------------------- tokens


def test_token_format() -> None:
    issued = generate_token()
    assert len(issued.token) == TOKEN_LENGTH == 60
    assert re.fullmatch(r"acc_[a-z0-9]{12}_[A-Za-z0-9_-]{43}", issued.token)
    parsed = parse_token(issued.token)
    assert parsed is not None and parsed.public_id == issued.public_id
    assert issued.secret_sha256 == hashlib.sha256(parsed.secret.encode()).hexdigest()
    assert secret_matches(issued.secret_sha256, parsed.secret)
    other = "B" if parsed.secret.endswith("A") else "A"  # always a different secret (1/64 flake)
    assert not secret_matches(issued.secret_sha256, parsed.secret[:-1] + other)
    assert not secret_matches(None, parsed.secret)
    assert scrub(issued.token) == "acc_[REDACTED]"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "acc_",
        "acc_abcdefghijkl_" + "a" * 42,
        "acc_abcdefghijkl_" + "a" * 44,
        "acx_abcdefghijkl_" + "a" * 43,
        "acc_ABCDEFGHIJKL_" + "a" * 43,
        "acc_abcdefghijk__" + "a" * 43,
        "acc_abcdefghijkl-" + "a" * 43,
        "acc_abcdefghijkl_" + "a" * 42 + "=",
    ],
)
def test_malformed_tokens_do_not_parse(value: str) -> None:
    assert parse_token(value) is None


# --------------------------------------------------------------------------- throttle


def test_sliding_window_limiter() -> None:
    now = [1000.0]
    limiter = SlidingWindowLimiter(3, 60, clock=lambda: now[0])
    for _ in range(3):
        assert limiter.retry_after("k") is None
        limiter.hit("k")
    assert limiter.retry_after("k") == 60
    assert limiter.retry_after("other") is None
    now[0] += 30
    assert limiter.retry_after("k") == 30
    now[0] += 30.5
    assert limiter.retry_after("k") is None
    limiter.hit("k")
    limiter.reset("k")
    assert limiter.retry_after("k") is None


def test_rate_limited_error_shape() -> None:
    err = rate_limited(42)
    assert err.status == 429 and err.code == "RATE_LIMITED"
    assert err.details == {"retry_after_seconds": 42} and err.headers == {"Retry-After": "42"}
