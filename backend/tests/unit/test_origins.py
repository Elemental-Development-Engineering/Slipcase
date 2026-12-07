from __future__ import annotations

import pytest

from accession.security.origins import (
    HostHeader,
    Origin,
    OriginError,
    host_from_host_header,
    is_allowlist_loopback,
    is_loopback_origin_host,
    is_private_ip_literal,
    normalize_allowed_host,
    normalize_base_url,
    normalize_host,
    parse_host_header,
    parse_origin,
    request_is_https,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Catalog.LAN.", "catalog.lan"),
        ("[::1]", "[::1]"),
        ("::1", "[::1]"),
        ("192.168.1.2", "192.168.1.2"),
    ],
)
def test_normalize_host(raw: str, expected: str) -> None:
    assert normalize_host(raw) == expected


@pytest.mark.parametrize("raw", ["", "host:8080", "a/b", "[::1", "[nothex]"])
def test_normalize_host_rejects(raw: str) -> None:
    with pytest.raises(OriginError):
        normalize_host(raw)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("localhost:5173", "localhost"),
        ("Catalog.LAN", "catalog.lan"),
        ("[::1]:8080", "[::1]"),
        ("127.0.0.1", "127.0.0.1"),
        ("", None),
        (None, None),
        ("host:port", None),
        ("[::1]x", None),
    ],
)
def test_host_from_host_header(header: str | None, expected: str | None) -> None:
    assert host_from_host_header(header) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://catalog.lan", Origin("https", "catalog.lan", 443)),
        ("http://catalog.lan:8080", Origin("http", "catalog.lan", 8080)),
        ("HTTP://LOCALHOST:5173/path?q=1", Origin("http", "localhost", 5173)),
        ("http://[::1]:8080/", Origin("http", "[::1]", 8080)),
        ("null", None),
        ("", None),
        ("file:///etc/passwd", None),
        ("https://user@catalog.lan", None),
        ("https://catalog.lan:99999", None),
    ],
)
def test_parse_origin(value: str, expected: Origin | None) -> None:
    assert parse_origin(value) == expected


def test_origin_serialize_omits_default_port() -> None:
    assert Origin("https", "a.lan", 443).serialize() == "https://a.lan"
    assert Origin("http", "a.lan", 8080).serialize() == "http://a.lan:8080"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://Catalog.LAN/", "https://catalog.lan"),
        ("https://catalog.lan:443", "https://catalog.lan"),
        ("http://catalog.lan:80", "http://catalog.lan"),
        ("http://10.0.0.5:8080", "http://10.0.0.5:8080"),
    ],
)
def test_normalize_base_url(raw: str, expected: str) -> None:
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["catalog.lan", "ftp://x.lan", "https://x.lan/sub", "https://x.lan?a=1", "https://x.lan#f"],
)
def test_normalize_base_url_rejects(raw: str) -> None:
    with pytest.raises(OriginError):
        normalize_base_url(raw)


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("localhost", True),
        ("LOCALHOST.", True),
        ("app.localhost", True),
        ("127.0.0.1", True),
        ("127.8.9.10", True),
        ("[::1]", True),
        ("0.0.0.0", True),
        ("[::ffff:127.0.0.1]", True),
        ("catalog.lan", False),
        ("192.168.1.2", False),
        ("localhost.example", False),
    ],
)
def test_derivation_loopback_definition(host: str, expected: bool) -> None:
    assert is_loopback_origin_host(host) is expected


def test_allowlist_loopback_is_the_three_names() -> None:
    assert all(is_allowlist_loopback(h) for h in ("localhost", "127.0.0.1", "[::1]"))
    assert not is_allowlist_loopback("127.0.0.2")
    assert not is_allowlist_loopback("app.localhost")


# --------------------------------------------------------------------------- Host header parsing


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("localhost:5173", HostHeader("localhost", 5173, "localhost")),
        ("Catalog.LAN", HostHeader("catalog.lan", None, "catalog.lan")),
        ("catalog.lan.", HostHeader("catalog.lan", None, "catalog.lan.")),
        ("[::1]:8080", HostHeader("[::1]", 8080, "[::1]")),
        ("[FD00::0001]", HostHeader("[fd00::1]", None, "[fd00::0001]")),
        ("192.168.0.9:8090", HostHeader("192.168.0.9", 8090, "192.168.0.9")),
        ("192.168.0.9:65535", HostHeader("192.168.0.9", 65535, "192.168.0.9")),
        ("", None),
        (None, None),
        ("host:port", None),
        ("host:", None),
        ("host:99999", None),
        ("host:-1", None),
        ("[::1]x", None),
        ("[::1]:", None),
        ("a:b:c", None),
        ("user@host", None),
    ],
)
def test_parse_host_header(header: str | None, expected: HostHeader | None) -> None:
    assert parse_host_header(header) == expected


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        # RFC 1918
        ("10.0.0.1", True),
        ("10.255.255.255", True),
        ("172.16.0.1", True),
        ("172.31.255.254", True),
        ("192.168.0.9", True),
        # CGNAT / Tailscale
        ("100.64.0.1", True),
        ("100.101.102.103", True),
        ("100.127.255.255", True),
        # IPv4 link-local and loopback
        ("169.254.1.1", True),
        ("127.0.0.1", True),
        ("127.8.9.10", True),
        # IPv6 ULA, link-local, loopback, v4-mapped private
        ("[fd7a:115c:a1e0::1]", True),
        ("[fc00::1]", True),
        ("[fe80::1]", True),
        ("[::1]", True),
        ("[::ffff:192.168.0.9]", True),
        ("[::ffff:c0a8:9]", True),
        # Public or special addresses
        ("8.8.8.8", False),
        ("172.32.0.1", False),
        ("172.15.255.255", False),
        ("100.63.255.255", False),
        ("100.128.0.0", False),
        ("192.169.0.1", False),
        ("0.0.0.0", False),
        ("255.255.255.255", False),
        ("224.0.0.1", False),
        ("[2001:db8::1]", False),
        ("[2606:4700::1111]", False),
        ("[::]", False),
        ("[::ffff:8.8.8.8]", False),
        ("[ff02::1]", False),
        # Names and non-canonical spellings never count
        ("192.168.0.9.evil.com", False),
        ("192.168.0.9.", False),
        ("192.168.000.9", False),
        ("192.168.0.09", False),
        ("3232235529", False),
        ("0xc0a80009", False),
        ("0300.0250.0.9", False),
        ("192.168.9", False),
        ("192.168.0.9 ", False),
        (" 192.168.0.9", False),
        ("[fe80::1%eth0]", False),
        ("[fe80::1%25eth0]", False),
        ("fd00::1", False),  # unbracketed IPv6 is not a Host literal
        ("[fd00::1", False),
        ("localhost", False),
        ("nas.lan", False),
        ("", False),
    ],
)
def test_is_private_ip_literal(literal: str, expected: bool) -> None:
    assert is_private_ip_literal(literal) is expected


@pytest.mark.parametrize(
    ("scheme", "host", "base", "expected"),
    [
        ("https", "192.168.0.9", None, True),
        ("wss", "192.168.0.9", None, True),
        ("http", "192.168.0.9", None, False),
        ("http", "x.ts.net", Origin("https", "x.ts.net", 443), True),  # TLS proxy not trusted
        ("http", "192.168.0.9", Origin("https", "x.ts.net", 443), False),
        ("http", "x.ts.net", Origin("http", "x.ts.net", 80), False),
        ("http", None, Origin("https", "x.ts.net", 443), False),
    ],
)
def test_request_is_https(
    scheme: str, host: str | None, base: Origin | None, expected: bool
) -> None:
    assert request_is_https(scheme, host, base) is expected


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        (None, True),  # Host without a port: a proxy that preserved the base URL's Host
        (8443, True),
        (8080, False),  # ADR-0014: the plain-http listener on the same host
    ],
)
def test_request_is_https_compares_an_explicit_host_port(port: int | None, expected: bool) -> None:
    base = Origin("https", "192.168.1.20", 8443)
    assert request_is_https("http", "192.168.1.20", base, port=port) is expected


# --------------------------------------------------------------------------- Settings host entries


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("nas.lan", "nas.lan"),
        ("  NAS.Lan  ", "nas.lan"),
        ("nas.lan.", "nas.lan"),
        ("catalog.tail1234.ts.net", "catalog.tail1234.ts.net"),
        ("my-nas", "my-nas"),
        ("xn--caf-dma.lan", "xn--caf-dma.lan"),
        ("203.0.113.7", "203.0.113.7"),
        ("[2001:db8::1]", "[2001:db8::1]"),
        ("2001:db8::1", "[2001:db8::1]"),
        ("[2001:DB8:0::1]", "[2001:db8::1]"),
        ("a" * 63 + ".lan", "a" * 63 + ".lan"),
    ],
)
def test_normalize_allowed_host(raw: str, expected: str) -> None:
    assert normalize_allowed_host(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "https://nas.lan",
        "nas.lan/path",
        "nas.lan:8090",
        "[::1]:8080",
        "*.lan",
        "nas*.lan",
        "user@nas.lan",
        "nas lan",
        "nas_lan",
        "-nas.lan",
        "nas-.lan",
        "nas..lan",
        ".nas.lan",
        "a" * 64 + ".lan",
        ("a" * 60 + ".") * 5,  # longer than 253
        "café.lan",
        "192.168.000.9",
        "3232235529",
        "0xc0a80009",
        "1.2.3",
        "nas.123",
        "[fe80::1%eth0]",
        "[nothex]",
        "nas.lan?x",
        "nas.lan#x",
    ],
)
def test_normalize_allowed_host_rejects(raw: str) -> None:
    with pytest.raises(OriginError):
        normalize_allowed_host(raw)
