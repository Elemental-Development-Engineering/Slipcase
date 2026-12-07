"""The self-signed certificate behind automatic HTTPS (ADR-0014)."""

from __future__ import annotations

import ipaddress
import os
import ssl
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

from accession.security import auto_tls
from accession.security.auto_tls import (
    RENEW_BEFORE,
    VALIDITY,
    CertificateError,
    ensure_certificate,
    read_certificate,
)

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def _cert(data_dir: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificate((data_dir / "tls" / "cert.pem").read_bytes())


def _sans(cert: x509.Certificate) -> tuple[set[str], set[str]]:
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return (
        set(san.get_values_for_type(x509.DNSName)),
        {str(ip) for ip in san.get_values_for_type(x509.IPAddress)},
    )


def test_generates_a_modern_server_certificate(tmp_path: Path) -> None:
    info = ensure_certificate(
        tmp_path, ("nas.lan", "192.168.1.20", "[fd00::5]"), hostname="a1b2c3d4e5f6", now=NOW
    )
    assert info.generated and info.reason == "missing"
    cert = _cert(tmp_path)
    key = cert.public_key()
    assert isinstance(key, ec.EllipticCurvePublicKey) and key.curve.name == "secp256r1"
    assert isinstance(cert.signature_hash_algorithm, hashes.SHA256)
    assert cert.issuer == cert.subject  # self-signed
    dns, ips = _sans(cert)
    assert dns == {"localhost", "a1b2c3d4e5f6", "nas.lan"}
    assert ips == {"127.0.0.1", "::1", "192.168.1.20", "fd00::5"}
    bc = cert.extensions.get_extension_for_class(x509.BasicConstraints)
    assert bc.critical and bc.value.ca is False
    ku = cert.extensions.get_extension_for_class(x509.KeyUsage)
    assert ku.critical and ku.value.digital_signature and not ku.value.key_cert_sign
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(eku) == [ExtendedKeyUsageOID.SERVER_AUTH]
    cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
    # Apple: at most 825 days for any TLS server certificate, 398 for publicly trusted ones.
    lifetime = cert.not_valid_after_utc - cert.not_valid_before_utc
    assert lifetime <= timedelta(days=398)
    assert cert.not_valid_before_utc <= NOW <= cert.not_valid_after_utc
    assert info.not_after == cert.not_valid_after_utc
    assert info.fingerprint_sha256 == ":".join(
        f"{b:02X}" for b in cert.fingerprint(hashes.SHA256())
    )
    assert info.dns_names == ("localhost", "a1b2c3d4e5f6", "nas.lan")
    assert info.ip_addresses == ("127.0.0.1", "::1", "192.168.1.20", "fd00::5")
    assert cert.serial_number > 0


def test_files_are_private_and_loadable_by_the_ssl_module(tmp_path: Path) -> None:
    info = ensure_certificate(tmp_path, (), now=datetime.now(UTC))
    tls_dir = tmp_path / "tls"
    assert stat.S_IMODE(tls_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(info.key_path.stat().st_mode) == 0o600
    assert info.key_path == tls_dir / "key.pem" and info.cert_path == tls_dir / "cert.pem"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(info.cert_path, info.key_path)
    assert not [p for p in tls_dir.iterdir() if p.name not in ("cert.pem", "key.pem")]


def test_tightens_loose_permissions_on_reuse(tmp_path: Path) -> None:
    ensure_certificate(tmp_path, (), now=NOW)
    os.chmod(tmp_path / "tls", 0o755)
    os.chmod(tmp_path / "tls" / "key.pem", 0o644)
    info = ensure_certificate(tmp_path, (), now=NOW)
    assert not info.generated
    assert stat.S_IMODE((tmp_path / "tls").stat().st_mode) == 0o700
    assert stat.S_IMODE(info.key_path.stat().st_mode) == 0o600


def test_reuses_the_stored_certificate(tmp_path: Path) -> None:
    first = ensure_certificate(tmp_path, ("nas.lan",), hostname="one", now=NOW)
    second = ensure_certificate(
        tmp_path, ("nas.lan",), hostname="two", now=NOW + timedelta(days=30)
    )
    assert not second.generated and second.reason is None
    assert second.fingerprint_sha256 == first.fingerprint_sha256
    # Fewer names than the certificate has still reuse it; the container name is not required.
    third = ensure_certificate(tmp_path, (), hostname="three", now=NOW + timedelta(days=60))
    assert third.fingerprint_sha256 == first.fingerprint_sha256


def test_regenerates_when_a_new_name_is_needed(tmp_path: Path) -> None:
    first = ensure_certificate(tmp_path, ("nas.lan",), now=NOW)
    second = ensure_certificate(tmp_path, ("nas.lan", "10.0.0.7"), now=NOW)
    assert second.generated and second.reason == "names"
    assert second.fingerprint_sha256 != first.fingerprint_sha256
    assert "10.0.0.7" in _sans(_cert(tmp_path))[1]


def test_regenerates_close_to_expiry(tmp_path: Path) -> None:
    first = ensure_certificate(tmp_path, (), now=NOW)
    nearly = first.not_after - RENEW_BEFORE + timedelta(minutes=1)
    renewed = ensure_certificate(tmp_path, (), now=nearly)
    assert renewed.generated and renewed.reason == "expiring"
    assert renewed.not_after > first.not_after
    assert ensure_certificate(tmp_path, (), now=nearly).generated is False


def test_regenerates_a_certificate_that_is_not_yet_valid(tmp_path: Path) -> None:
    ensure_certificate(tmp_path, (), now=NOW + timedelta(days=100))  # clock was ahead
    info = ensure_certificate(tmp_path, (), now=NOW)
    assert info.generated and info.reason == "not_yet_valid"


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (lambda d: (d / "cert.pem").write_text("not a certificate"), "unreadable"),
        (lambda d: (d / "key.pem").write_text("not a key"), "unreadable"),
        (lambda d: (d / "cert.pem").unlink(), "missing"),
        (lambda d: (d / "key.pem").unlink(), "missing"),
    ],
)
def test_regenerates_missing_or_unparseable_files(tmp_path: Path, damage, reason: str) -> None:
    ensure_certificate(tmp_path, (), now=NOW)
    damage(tmp_path / "tls")
    info = ensure_certificate(tmp_path, (), now=NOW)
    assert info.generated and info.reason == reason
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(info.cert_path, info.key_path)


def test_regenerates_when_key_and_certificate_do_not_match(tmp_path: Path) -> None:
    ensure_certificate(tmp_path, (), now=NOW)
    key_pem = (tmp_path / "tls" / "key.pem").read_bytes()
    (tmp_path / "tls" / "key.pem").unlink()
    ensure_certificate(tmp_path, (), now=NOW)  # new pair
    (tmp_path / "tls" / "key.pem").write_bytes(key_pem)  # old key, new certificate
    info = ensure_certificate(tmp_path, (), now=NOW)
    assert info.generated and info.reason == "key_mismatch"


def test_an_invalid_hostname_is_left_out(tmp_path: Path) -> None:
    ensure_certificate(tmp_path, (), hostname="bad_name", now=NOW)
    assert _sans(_cert(tmp_path))[0] == {"localhost"}
    (tmp_path / "b").mkdir()
    ensure_certificate(tmp_path / "b", (), hostname="10.1.2.3", now=NOW)
    dns, ips = _sans(_cert(tmp_path / "b"))
    assert dns == {"localhost"} and "10.1.2.3" not in ips  # an IP is never a DNS name


def test_unwritable_directory_raises_certificate_error(tmp_path: Path) -> None:
    (tmp_path / "tls").write_text("a file where the directory should be")
    with pytest.raises(CertificateError, match="tls"):
        ensure_certificate(tmp_path, (), now=NOW)


def test_read_certificate_never_writes(tmp_path: Path) -> None:
    assert read_certificate(tmp_path) is None
    assert not (tmp_path / "tls").exists()
    made = ensure_certificate(tmp_path, ("nas.lan",), now=NOW)
    info = read_certificate(tmp_path)
    assert info is not None and info.fingerprint_sha256 == made.fingerprint_sha256
    assert info.dns_names == made.dns_names and not info.generated
    (tmp_path / "tls" / "cert.pem").write_text("garbage")
    assert read_certificate(tmp_path) is None


def test_validity_is_under_apples_limits() -> None:
    # support.apple.com/102028 (398 days, public roots) and /103769 (825 days, all server certs).
    assert timedelta(days=398) >= VALIDITY + auto_tls.BACKDATE
    assert RENEW_BEFORE < VALIDITY


def test_ip_addresses_are_ip_entries(tmp_path: Path) -> None:
    ensure_certificate(tmp_path, ("[::1]", "127.0.0.1"), now=NOW)
    san = _cert(tmp_path).extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert ipaddress.ip_address("::1") in san.get_values_for_type(x509.IPAddress)
    assert "::1" not in san.get_values_for_type(x509.DNSName)


def test_start_up_leaves_bad_https_hosts_out_with_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A bad HTTPS_HOSTS entry (the installer writes the host's own name) never stops HTTPS."""
    from accession.__main__ import _https_listener
    from accession.config import Settings

    settings = Settings(data_dir=tmp_path, https_hosts=("nas.lan", "bad_name.lan", "10.0.0.7"))
    with caplog.at_level("WARNING"):
        listener = _https_listener(settings)
    assert listener is not None
    dns, ips = _sans(_cert(tmp_path))
    assert "nas.lan" in dns and "10.0.0.7" in ips
    assert not any("bad_name" in name for name in dns)
    warnings = [
        r for r in caplog.records if getattr(r, "event", "") == "startup.auto_https_hosts_ignored"
    ]
    assert len(warnings) == 1 and "'bad_name.lan'" in warnings[0].getMessage()
