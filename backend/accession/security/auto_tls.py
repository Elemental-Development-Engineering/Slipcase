"""The self-signed certificate behind automatic HTTPS (ADR-0014).

:func:`ensure_certificate` keeps one certificate and private key in ``$DATA_DIR/tls/``
(directory ``0700``, key ``0600``; the root filesystem is read-only in the container, so the data
volume is the only place to keep them). The stored pair is reused across restarts, so a phone
that accepted it once is not warned again; it is replaced only when

* a file is missing or cannot be parsed (``missing`` / ``unreadable``), or the key does not
  belong to the certificate (``key_mismatch``);
* it expires within :data:`RENEW_BEFORE` (``expiring``) or is not valid yet (``not_yet_valid``,
  the clock was wrong when it was made);
* its names no longer cover the required names (``names``): ``localhost``, ``127.0.0.1``,
  ``::1`` and every ``HTTPS_HOSTS`` entry. The container hostname is included when the
  certificate is made but is not required on reuse (it changes whenever the container is
  recreated, and a new name would mean a new warning on every phone).

Choices (each deliberate, see ADR-0014 for sources):

* **ECDSA P-256 with SHA-256**: accepted by every current browser and TLS stack, small and fast.
* **Self-signed leaf**: ``basicConstraints CA:FALSE`` (critical), ``keyUsage digitalSignature``
  (critical; the only use an ECDHE-ECDSA server key needs), ``extendedKeyUsage serverAuth``
  (Apple requires it for TLS server certificates), ``subjectAltName`` with DNS and IP entries
  (browsers ignore the subject CN), subject and authority key identifiers.
* **397 days** (plus one hour back-dated against clock skew, 398 days in all): Apple refuses TLS
  server certificates valid for more than 825 days on iOS 13+/macOS 10.15+ and publicly trusted
  ones valid for more than 398 days; staying at the stricter limit keeps the certificate inside
  every limit a browser has published, while a phone sees a new warning at most once a year.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import secrets
import socket
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from accession.security.origins import OriginError, normalize_allowed_host

__all__ = [
    "BACKDATE",
    "CERT_FILE",
    "KEY_FILE",
    "RENEW_BEFORE",
    "TLS_DIR",
    "VALIDITY",
    "AutoHttpsStatus",
    "CertificateError",
    "CertificateInfo",
    "container_hostname",
    "ensure_certificate",
    "read_certificate",
    "required_names",
]

TLS_DIR = "tls"
CERT_FILE = "cert.pem"
KEY_FILE = "key.pem"
#: Validity of a new certificate (see the module docstring for why 397 days).
VALIDITY = timedelta(days=397)
#: ``notBefore`` is set this far in the past so a device whose clock is a little behind accepts it.
BACKDATE = timedelta(hours=1)
#: Replace the certificate when it has less than this left.
RENEW_BEFORE = timedelta(days=30)

#: Names every automatic certificate carries (and must still carry to be reused).
FIXED_DNS = ("localhost",)
FIXED_IPS = ("127.0.0.1", "::1")

_IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class CertificateError(Exception):
    """The certificate could not be made or stored; the message names the path."""


@dataclass(frozen=True, slots=True)
class CertificateInfo:
    cert_path: Path
    key_path: Path
    #: SHA-256 of the DER certificate, upper-case hex pairs joined by ``:``.
    fingerprint_sha256: str
    not_before: datetime
    not_after: datetime
    dns_names: tuple[str, ...]
    ip_addresses: tuple[str, ...]
    #: True when this call made a new certificate.
    generated: bool = False
    #: Why it was made (``missing``, ``unreadable``, ``key_mismatch``, ``expiring``,
    #: ``not_yet_valid``, ``names``), ``None`` when the stored one was reused.
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class AutoHttpsStatus:
    """The running automatic HTTPS listener (``app.state.auto_https``; ``None`` when off)."""

    #: The port the listener is bound to inside the container (``HTTPS_PORT``).
    port: int
    #: The port a browser uses: ``PUBLISHED_HTTPS_PORT``, else ``port``.
    published_port: int
    certificate: CertificateInfo


def _split(hosts: tuple[str, ...]) -> tuple[list[str], list[_IPAddress]]:
    dns: list[str] = []
    ips: list[_IPAddress] = []
    for host in hosts:
        literal = host[1:-1] if host.startswith("[") else host
        try:
            ips.append(ipaddress.ip_address(literal))
        except ValueError:
            dns.append(host)
    return dns, ips


def required_names(https_hosts: tuple[str, ...]) -> tuple[list[str], list[_IPAddress]]:
    """DNS names and IP addresses a reused certificate must cover."""
    dns, ips = _split(https_hosts)
    return (
        list(dict.fromkeys([*FIXED_DNS, *dns])),
        list(dict.fromkeys([*(ipaddress.ip_address(a) for a in FIXED_IPS), *ips])),
    )


def container_hostname() -> str | None:
    """This machine's (container's) host name when it is a valid DNS name, else ``None``."""
    return _valid_hostname(socket.gethostname())


def _valid_hostname(name: str | None) -> str | None:
    if not name:
        return None
    try:
        host = normalize_allowed_host(name)
    except OriginError:
        return None
    literal = host[1:-1] if host.startswith("[") else host
    try:
        ipaddress.ip_address(literal)
    except ValueError:
        return host
    return None  # an IP literal is not a host name


def _fingerprint(cert: x509.Certificate) -> str:
    return ":".join(f"{b:02X}" for b in cert.fingerprint(hashes.SHA256()))


def _info(
    cert: x509.Certificate,
    tls_dir: Path,
    *,
    generated: bool = False,
    reason: str | None = None,
) -> CertificateInfo:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        dns = tuple(san.get_values_for_type(x509.DNSName))
        ips = tuple(str(ip) for ip in san.get_values_for_type(x509.IPAddress))
    except x509.ExtensionNotFound:
        dns, ips = (), ()
    return CertificateInfo(
        cert_path=tls_dir / CERT_FILE,
        key_path=tls_dir / KEY_FILE,
        fingerprint_sha256=_fingerprint(cert),
        not_before=cert.not_valid_before_utc,
        not_after=cert.not_valid_after_utc,
        dns_names=dns,
        ip_addresses=ips,
        generated=generated,
        reason=reason,
    )


def _load(tls_dir: Path) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey | None] | str:
    """The stored pair, or the reason it cannot be used (``missing`` / ``unreadable``)."""
    cert_path, key_path = tls_dir / CERT_FILE, tls_dir / KEY_FILE
    if not cert_path.is_file() or not key_path.is_file():
        return "missing"
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm, OSError):
        return "unreadable"
    return cert, key if isinstance(key, ec.EllipticCurvePrivateKey) else None


def _problem(
    cert: x509.Certificate,
    key: ec.EllipticCurvePrivateKey | None,
    https_hosts: tuple[str, ...],
    now: datetime,
) -> str | None:
    public = key.public_key() if key is not None else None
    if public is None or public != cert.public_key():
        return "key_mismatch"
    if now < cert.not_valid_before_utc:
        return "not_yet_valid"
    if cert.not_valid_after_utc - now < RENEW_BEFORE:
        return "expiring"
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return "names"
    have_dns = set(san.get_values_for_type(x509.DNSName))
    have_ips = set(san.get_values_for_type(x509.IPAddress))
    want_dns, want_ips = required_names(https_hosts)
    if not set(want_dns) <= have_dns or not set(want_ips) <= have_ips:
        return "names"
    return None


def _build(
    https_hosts: tuple[str, ...], hostname: str | None, now: datetime
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    dns, ips = required_names(https_hosts)
    if hostname is not None and hostname not in dns:
        dns.insert(1, hostname)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Accession (self-signed)"),
            x509.NameAttribute(NameOID.COMMON_NAME, f"Accession on {hostname or 'localhost'}"),
        ]
    )
    public = key.public_key()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(public)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - BACKDATE)
        .not_valid_after(now + VALIDITY)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.SubjectAlternativeName(
                [*(x509.DNSName(d) for d in dns), *(x509.IPAddress(ip) for ip in ips)]
            ),
            critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(public), critical=False)
        .sign(key, hashes.SHA256())
    )
    return cert, key


def _write(path: Path, data: bytes, mode: int) -> None:
    """Write ``data`` to ``path`` atomically with ``mode`` (never readable by others meanwhile)."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)  # O_CREAT honours the umask
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _prepare_dir(tls_dir: Path) -> None:
    try:
        tls_dir.mkdir(mode=0o700, exist_ok=True)
        if not tls_dir.is_dir():
            raise NotADirectoryError(str(tls_dir))
        os.chmod(tls_dir, 0o700)
        key = tls_dir / KEY_FILE
        if key.is_file():
            os.chmod(key, 0o600)
    except OSError as exc:
        raise CertificateError(f"cannot use {tls_dir}: {exc.strerror or exc}") from exc


def ensure_certificate(
    data_dir: Path,
    https_hosts: tuple[str, ...],
    *,
    hostname: str | None = None,
    now: datetime | None = None,
) -> CertificateInfo:
    """Reuse or (re)make the certificate in ``data_dir/tls`` (see the module docstring).

    ``hostname`` is added to a new certificate when it is a valid DNS name. Raises
    :class:`CertificateError` when the directory or files cannot be written.
    """
    now = now or datetime.now(UTC)
    tls_dir = data_dir / TLS_DIR
    _prepare_dir(tls_dir)
    loaded = _load(tls_dir)
    reason: str | None
    if isinstance(loaded, str):
        reason = loaded
    else:
        reason = _problem(loaded[0], loaded[1], https_hosts, now)
        if reason is None:
            return _info(loaded[0], tls_dir)
    cert, key = _build(https_hosts, _valid_hostname(hostname), now)
    try:
        _write(
            tls_dir / KEY_FILE,
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ),
            0o600,
        )
        _write(tls_dir / CERT_FILE, cert.public_bytes(serialization.Encoding.PEM), 0o644)
    except OSError as exc:
        raise CertificateError(f"cannot write the certificate in {tls_dir}: {exc}") from exc
    return _info(cert, tls_dir, generated=True, reason=reason)


def read_certificate(
    data_dir: Path, https_hosts: tuple[str, ...] = (), *, now: datetime | None = None
) -> CertificateInfo | None:
    """The stored certificate, or ``None`` when there is none usable. Never writes (doctor).

    ``reason`` says why the next start would replace it (same rules as
    :func:`ensure_certificate`), ``None`` when it would be reused."""
    tls_dir = data_dir / TLS_DIR
    loaded = _load(tls_dir)
    if isinstance(loaded, str):
        return None
    reason = _problem(loaded[0], loaded[1], https_hosts, now or datetime.now(UTC))
    return _info(loaded[0], tls_dir, reason=reason)
