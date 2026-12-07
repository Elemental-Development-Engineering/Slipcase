from __future__ import annotations

import ipaddress
from pathlib import Path

import pytest

from accession.config import ConfigError, Settings, effective_base_url, load_settings


def test_defaults_match_adr_0010() -> None:
    s = Settings()
    assert s.base_url is None
    assert s.port == 8080
    assert s.tz == "UTC"
    assert s.data_dir == Path("/data")
    assert s.backup_dir == Path("/backups")
    assert s.tls_cert_file is None and s.tls_key_file is None
    assert s.trusted_proxies == ()
    assert s.allowed_hosts == ()
    assert s.mcp_enabled is False
    assert s.ai_enabled is False
    assert s.tmdb_api_key is None
    assert s.openlibrary_contact is None
    assert s.backup_schedule == "daily"
    assert s.backup_retention == 7
    assert s.log_level == "info"
    assert s.auto_migrate is True
    assert s.database_path == Path("/data/db/catalog.sqlite3")
    assert not s.is_env_set("tz")


def test_reads_unprefixed_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BASE_URL", "HTTPS://Catalog.Example.LAN:443/")
    monkeypatch.setenv("PORT", "9090")
    monkeypatch.setenv("TZ", "Europe/London")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.1, 172.16.0.0/12;[::1]")
    monkeypatch.setenv("ALLOWED_HOSTS", "Catalog.LAN., 192.168.1.20,::1")
    monkeypatch.setenv("MCP_ENABLED", "true")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("AUTO_MIGRATE", "false")
    monkeypatch.setenv("TMDB_API_KEY", "secret-key")
    s = load_settings()
    assert s.base_url == "https://catalog.example.lan"
    assert s.port == 9090
    assert s.tz == "Europe/London" and s.is_env_set("tz")
    assert s.data_dir == tmp_path
    assert s.trusted_proxies == (
        ipaddress.ip_network("10.0.0.1/32"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("::1/128"),
    )
    assert s.allowed_hosts == ("catalog.lan", "192.168.1.20", "[::1]")
    assert s.mcp_enabled is True
    assert s.log_level == "debug"
    assert s.auto_migrate is False
    assert s.tmdb_api_key is not None and s.tmdb_api_key.get_secret_value() == "secret-key"
    assert "secret-key" not in repr(s)


def test_empty_env_value_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BASE_URL", "")
    monkeypatch.setenv("TZ", "")
    s = load_settings()
    assert s.base_url is None
    assert not s.is_env_set("tz")


@pytest.mark.parametrize(
    ("name", "value", "needle"),
    [
        ("PORT", "0", "PORT"),
        ("PORT", "eighty", "PORT"),
        ("TZ", "Mars/Olympus", "TZ: unknown IANA time zone"),
        ("BASE_URL", "ftp://catalog.lan", "BASE_URL"),
        ("BASE_URL", "https://catalog.lan/app", "origin only"),
        ("BASE_URL", "https://user:pw@catalog.lan", "credentials"),
        ("TRUSTED_PROXIES", "proxy.lan", "TRUSTED_PROXIES"),
        ("ALLOWED_HOSTS", "https://catalog.lan", "bare host"),
        ("ALLOWED_HOSTS", "catalog.lan:8443", "without a port"),
        ("MCP_ENABLED", "perhaps", "MCP_ENABLED"),
        ("LOG_LEVEL", "verbose", "LOG_LEVEL"),
        ("BACKUP_SCHEDULE", "fortnightly", "BACKUP_SCHEDULE"),
        ("BACKUP_RETENTION", "0", "BACKUP_RETENTION"),
        ("TLS_CERT_FILE", "/x/cert.pem", "set together"),
    ],
)
def test_invalid_values_fail_with_clear_message(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, needle: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert needle in str(exc.value)
    assert str(exc.value).startswith("Invalid configuration:")


def test_tls_files_checked_at_runtime(tmp_path: Path) -> None:
    s = Settings(tls_cert_file=tmp_path / "c.pem", tls_key_file=tmp_path / "k.pem")
    assert s.tls_enabled
    with pytest.raises(ConfigError, match="TLS_CERT_FILE"):
        s.check_runtime_files()
    (tmp_path / "c.pem").write_text("x")
    (tmp_path / "k.pem").write_text("x")
    s.check_runtime_files()


def test_effective_base_url_env_wins() -> None:
    assert effective_base_url(Settings(), None) is None
    assert effective_base_url(Settings(), "https://stored.lan") == "https://stored.lan"
    env = Settings(base_url="https://env.lan")
    assert effective_base_url(env, "https://stored.lan") == "https://env.lan"
    assert effective_base_url(Settings(), "not a url") is None


def test_backup_destination_falls_back_to_data_dir(tmp_path: Path) -> None:
    s = Settings(data_dir=tmp_path / "data", backup_dir=tmp_path / "missing")
    assert s.backup_destination() == tmp_path / "data" / "backups"
    (tmp_path / "missing").mkdir()
    assert s.backup_destination() == tmp_path / "missing"


def test_m4_provider_and_job_defaults() -> None:
    s = Settings()
    assert s.providers_enabled is None  # per-provider app setting decides (default off)
    assert s.providers_offline is False
    assert s.jobs_enabled is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("openlibrary, TMDB;openlibrary", ("openlibrary", "tmdb")),
        ("none", ()),
        ("NONE", ()),
        ("", None),
    ],
)
def test_providers_enabled_parsing(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: tuple[str, ...] | None
) -> None:
    monkeypatch.setenv("PROVIDERS_ENABLED", value)
    monkeypatch.setenv("PROVIDERS_OFFLINE", "true")
    monkeypatch.setenv("JOBS_ENABLED", "false")
    s = load_settings()
    assert s.providers_enabled == expected
    assert s.providers_offline is True and s.jobs_enabled is False
    assert s.is_env_set("providers_offline")


@pytest.mark.parametrize(
    ("name", "value", "needle"),
    [
        ("PROVIDERS_ENABLED", "open-library", "PROVIDERS_ENABLED"),
        ("PROVIDERS_ENABLED", "none,tmdb", "not a provider name"),
        ("PROVIDERS_OFFLINE", "sometimes", "PROVIDERS_OFFLINE"),
        ("JOBS_ENABLED", "maybe", "JOBS_ENABLED"),
    ],
)
def test_invalid_m4_values_fail_clearly(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, needle: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert needle in str(exc.value)


# ---------------------------------------------------------------- automatic HTTPS (ADR-0014)


def test_auto_https_defaults() -> None:
    s = Settings()
    assert s.auto_https is True
    assert s.https_port == 8443
    assert s.https_hosts == () and s.https_names == () and s.https_hosts_ignored == ()
    assert s.published_https_port is None
    assert s.auto_https_active is True
    assert s.effective_published_https_port == 8443


def test_auto_https_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_HTTPS", "false")
    monkeypatch.setenv("HTTPS_PORT", "9443")
    monkeypatch.setenv(
        "HTTPS_HOSTS", " NAS.lan., 192.168.1.20 ,fd00::5, [::1];catalog.tail1234.ts.net,nas.lan"
    )
    monkeypatch.setenv("PUBLISHED_HTTPS_PORT", "443")
    s = load_settings()
    assert s.auto_https is False and s.auto_https_active is False
    assert s.https_port == 9443
    assert s.https_names == (
        "nas.lan",
        "192.168.1.20",
        "[fd00::5]",
        "[::1]",
        "catalog.tail1234.ts.net",
    )
    assert s.https_hosts_ignored == ()
    assert s.published_https_port == 443
    assert s.effective_published_https_port == 443


@pytest.mark.parametrize("hosts", ["", " ", " , ,"])
def test_empty_https_hosts_and_published_port_mean_none(
    monkeypatch: pytest.MonkeyPatch, hosts: str
) -> None:
    # compose.yaml passes `HTTPS_HOSTS: ${HTTPS_HOSTS:-}` and `PUBLISHED_HTTPS_PORT` always.
    monkeypatch.setenv("HTTPS_HOSTS", hosts)
    monkeypatch.setenv("PUBLISHED_HTTPS_PORT", "")
    s = load_settings()
    assert s.https_hosts == ()
    assert s.published_https_port is None
    assert s.auto_https_active is True
    assert s.effective_published_https_port == 8443


def test_operator_certificate_turns_automatic_https_off(tmp_path: Path) -> None:
    s = Settings(tls_cert_file=tmp_path / "c.pem", tls_key_file=tmp_path / "k.pem")
    assert s.auto_https is True and s.auto_https_active is False


@pytest.mark.parametrize(
    ("name", "value", "needle"),
    [
        ("HTTPS_PORT", "0", "HTTPS_PORT"),
        ("HTTPS_PORT", "70000", "HTTPS_PORT"),
        ("PUBLISHED_HTTPS_PORT", "0", "PUBLISHED_HTTPS_PORT"),
        ("AUTO_HTTPS", "sometimes", "AUTO_HTTPS"),
    ],
)
def test_invalid_auto_https_values_fail_clearly(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, needle: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert needle in str(exc.value)


def test_bad_https_hosts_entries_are_left_out_not_fatal(monkeypatch: pytest.MonkeyPatch) -> None:
    # Automatic HTTPS never blocks start-up, and the installer writes this from the host name.
    bad = ["https://nas.lan", "nas.lan:8443", "*.lan", "192.168.1.020", "bad_name.lan", "1234"]
    monkeypatch.setenv("HTTPS_HOSTS", ",".join(["Garage-Agent", *bad, "192.168.1.20"]))
    s = load_settings()
    assert s.https_names == ("garage-agent", "192.168.1.20")
    assert [item for item, _ in s.https_hosts_ignored] == bad
    assert all(why for _, why in s.https_hosts_ignored)


def test_https_port_must_differ_from_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORT", "8443")
    with pytest.raises(ConfigError, match="HTTPS_PORT"):
        load_settings()
    monkeypatch.setenv("AUTO_HTTPS", "false")
    assert load_settings().port == 8443  # no second listener, no clash
