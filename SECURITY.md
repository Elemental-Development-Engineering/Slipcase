# Security policy

## Reporting a vulnerability

Please do **not** open a public issue. Report privately through GitHub's
"Report a vulnerability" (Security Advisories) on this repository, with steps to reproduce and
the affected version. You should receive an acknowledgement within 7 days.

## Supported versions

Pre-release: only the latest commit on the default branch. After 1.0, the latest minor release.

## Deployment expectations

Accession is designed for private networks (LAN/Tailscale) and is not meant to be exposed to the
public internet. Any agent or user who can use the Docker socket or read the data directory can
bypass every API safeguard. See `docs/security.md`.
