# ADR-0014 — Automatic HTTPS with a self-signed certificate

- **Status:** Superseded, 2026-12-06. Slipcase now uses one application port. Follow
  [ADR-0008](ADR-0008-mobile-https-and-scanner.md) and the [deployment guide](../deployment.md)
  for reverse proxy, Tailscale Serve and operator TLS configuration. The original decision is recorded below.
- **Supersedes in part:** ADR-0008 "HTTPS options" (the rejected "self-signed auto cert"
  alternative), D29 (the app never opening a TLS port by itself)
- **Related:** ADR-0010 (environment contract), `docs/security.md` §4.2, §5 and T15/T20,
  `docs/deployment.md` §3 and §4, `docs/api-contract.md` §8.2

## Context

Live barcode scanning needs `getUserMedia()`, which browsers expose only in a secure context
(Media Capture and Streams marks `navigator.mediaDevices` `[SecureContext]`). Until now that
meant a household had to set up a reverse proxy or Tailscale Serve before the phone camera
worked; over plain `http://192.168.x.x` the scanner falls back to taking a photo. That set-up is
the largest hurdle for a non-expert. ADR-0008 had rejected a self-signed certificate because
phones do not trust one. The product owner decided on 2026-12-05 that Slipcase makes its own
HTTPS: a person taps through the browser's warning once, and the camera then works.

The W3C Secure Contexts specification decides "potentially trustworthy" by the URL scheme
(§3.1: an `https` origin is potentially trustworthy) and says nothing about certificate errors,
so whether a page reached by clicking through a certificate warning is a secure context is
browser behaviour that must be checked on devices (below).

## Decision

### Two listeners, one app

When `AUTO_HTTPS` is on (the default) and the operator has not set `TLS_CERT_FILE` and
`TLS_KEY_FILE`, `python -m slipcase` serves the **same ASGI app object** on HTTP `PORT` (8080)
and on HTTPS `HTTPS_PORT` (8443) from **one process and one event loop**
(`slipcase/serve.py`, `DualServer`):

- two `uvicorn.Server` listeners share the loop; the app's lifespan runs **once**, through one
  `LifespanOn` started before either socket is opened and shut down after both listeners have
  stopped and drained. Each listener gets a no-op lifespan that shares the real one's state. So
  the setup code, rate limiters, job worker, MCP session manager and database engine exist once;
- the coordinator owns SIGINT/SIGTERM (as Uvicorn does: graceful shutdown of both listeners, a
  second SIGINT forces exit, captured signals are re-raised afterwards), so `docker stop` and
  Ctrl-C behave as before;
- exit statuses are unchanged: `3` when start-up fails (lifespan error, HTTP port in use);
- **automatic HTTPS never stops the app**: if the certificate cannot be written or the HTTPS
  port cannot be bound, one warning (`startup.auto_https_unavailable`) is logged and HTTP keeps
  serving.

With an operator certificate the single TLS listener on `PORT` is unchanged (Profile 3), and
`AUTO_HTTPS=false` gives today's single HTTP listener; both still go through `uvicorn.run`.

### The certificate

Kept in `$DATA_DIR/tls/` (`cert.pem`, `key.pem`; directory `0700`, key `0600`), because `/data`
is the only writable persistent path in the container. Choices:

| Property | Value | Why |
|---|---|---|
| Key | ECDSA P-256 | Supported by every current TLS stack and browser; small and fast. |
| Signature | SHA-256 | Apple requires a SHA-2 signature for TLS server certificates [1]. |
| Shape | self-signed leaf, `basicConstraints CA:FALSE` (critical), `keyUsage digitalSignature` (critical), `extendedKeyUsage serverAuth` | Apple requires the serverAuth EKU [1]; nothing else is needed for an ECDHE-ECDSA server key. Not a CA: installing it as trusted can never let it vouch for other sites. |
| Names | `subjectAltName`: `localhost`, `127.0.0.1`, `::1`, the container hostname, every `HTTPS_HOSTS` entry (DNS names and IP literals, validated like Settings → Other addresses; an invalid entry is left out with one warning, because the installer writes the host's own name there and automatic HTTPS must never stop start-up) | Browsers match names only in the SAN, never the CN [1]. |
| Validity | 397 days, `notBefore` one hour in the past (398 days in all) | Apple refuses TLS server certificates valid for more than 825 days [1] and, for certificates from publicly trusted roots, more than 398 days [2]. 398 is the stricter published limit; staying within it means no browser limit applies, and a phone sees a new warning at most about once a year. |

The stored pair is **reused across restarts** (so phones do not warn again) and replaced only
when a file is missing or unparseable, the key does not match, it expires within 30 days, it is
not yet valid, or its names no longer cover `localhost`, `127.0.0.1`, `::1` and `HTTPS_HOSTS`
(the container hostname is not required on reuse: it changes whenever the container is
recreated). The SHA-256 fingerprint is logged at start (`startup.auto_https`) and shown by
`slipcase-admin doctor`, so a careful person can compare it with what the phone shows.

**No HSTS**, ever, on this listener: with HSTS a browser stops offering to proceed past a
certificate error, which would lock people out.

**Backups and restores.** Archives contain only the database snapshot, referenced images and
exports (an allowlist, ADR-0007), so `$DATA_DIR/tls/` and the private key are never in a backup
or export; a restore swaps only the database and `images/` and leaves `tls/` alone, so HTTPS and
the phones' acceptance survive it. A restored instance on another machine makes its own
certificate on first start. Both are tested.

### Sessions across the two addresses

Cookies are not separated by port (RFC 6265bis §1), and a non-`Secure` cookie is also sent over
HTTPS. A session started at `http://host:8080` therefore **carries over** to `https://host:8443`
with no new sign-in. The reverse needs care: RFC 6265bis §5.7 step 16 makes a browser ignore a
plain-HTTP `Set-Cookie` whose name matches an existing `Secure` cookie, so with one cookie name
a person who once signed in over HTTPS could never sign in over HTTP again in that browser.
Over HTTPS the session cookie is therefore named **`__Host-slipcase_session`** (the prefix makes
the browser require `Secure`, `Path=/` and no `Domain`, RFC 6265bis §4.1.3.2); over plain HTTP it
stays `slipcase_session`. The resolver prefers the `__Host-` cookie; signing out over HTTPS
ends both sessions and clears both cookies. Cookie security is not weakened: the HTTPS cookie is
stricter than before.

Two related rules (`slipcase/security/auth.py`, `origins.py`):

- the `Secure`/`__Host-` decision also follows a validated same-origin `https` `Origin` (same
  host and port as `Host`), which covers an HTTPS proxy on a name that is not in
  `TRUSTED_PROXIES`. Only a page that really is `https` at that host and port sends such an
  `Origin`; a client forging it only obtains a cookie it could present anyway;
- "the base URL is `https` and `Host` is its host" now also compares an explicit `Host` port.
  An admin signing in on the secure address can make the base URL `https://192.168.1.20:8443`;
  without the port check, `http://192.168.1.20:8080` would have been judged HTTPS and its
  sign-in refused as a downgrade.

### The UI

`GET /api/v1/connection` (public, non-sensitive) returns `{auto_https, https_port}` once the
listener serves (`https_port` is `PUBLISHED_HTTPS_PORT`, else `HTTPS_PORT`). On a plain-HTTP page
the Scan notice and the HTTPS guide then offer **Switch to the secure address**
(`https://<same host>:<port><same path>`) with two sentences: the browser warns once because
the certificate was made by this Slipcase server, and how to continue (Safari: Show Details,
then visit this website; Chrome: Advanced, then Proceed). Nothing is shown on a secure page or
when automatic HTTPS is off.

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| Two processes (one per port) | Two copies of in-memory state: two setup codes, two rate limiters, two job workers on one SQLite file. |
| One `uvicorn.Server` with two sockets | Uvicorn applies one SSL context to every socket of a server. |
| Hypercorn or another server with multi-bind | A new server dependency and a different HTTP stack for one feature. |
| Redirect HTTP to HTTPS | Breaks agents, scripts and computers that use the plain address; the brief keeps HTTP as is. |
| A local CA plus leaf (mkcert-style) | Only helps if the CA is installed on every phone, which is the step this feature removes; a CA key on the server is a larger risk than a leaf key. Remains the upgrade path for people who want no warning. |
| ACME (Let's Encrypt) | Needs a public DNS name and outbound access; still P1. |
| Longer validity (e.g. 825 days) | Inside Apple's general limit but outside the 398-day limit browsers enforce for public certificates; no benefit worth the risk of a hard failure. |

## Consequences

- The container exposes 8443 as well as 8080; compose publishes it (installer work).
- A phone shows a certificate warning on first visit to the secure address, and again only when
  the certificate is replaced (about yearly, or when `HTTPS_HOSTS` gains a name).
- `doctor`'s `tls` check reports the port, fingerprint, expiry and names, and warns when the
  next start will replace the certificate.
- A real certificate (Tailscale Serve, a reverse proxy, or operator files) is still the better
  choice where available: no warning, and protection from the first visit (`docs/security.md`).

## Verification

Checked here: certificate generation, reuse and renewal (unit tests); both listeners in a real
process with HTTP and verified HTTPS requests, sessions, a shared rate limiter, signals and exit
codes (integration tests); the built image with a read-only root and UID 4321 (certificate in
`/data/tls`, both ports, healthcheck healthy, reuse after restart). **Not checked here (needs
real phones):** that iOS Safari and Android Chrome let a person proceed past this certificate's
warning, then treat the page as a secure context and allow `getUserMedia()`. That is V-19 in
`docs/verification-pending.md`, with a checklist.

## Sources

1. Apple, "Requirements for trusted certificates in iOS 13 and macOS 10.15",
   <https://support.apple.com/en-us/103769> (SHA-2, SAN, serverAuth EKU, at most 825 days).
2. Apple, "About upcoming limits on trusted certificates",
   <https://support.apple.com/en-us/102028> (at most 398 days for certificates issued from
   preinstalled roots on or after 2020-09-01; not for user-added roots).
3. W3C, Secure Contexts, §3.1 "Is origin potentially trustworthy?",
   <https://w3c.github.io/webappsec-secure-contexts/>.
4. W3C, Media Capture and Streams, `MediaDevices` and `navigator.mediaDevices` are
   `[SecureContext]`, <https://w3c.github.io/mediacapture-main/>.
5. IETF, draft-ietf-httpbis-rfc6265bis-22, §1, §4.1.3.2 and §5.7,
   <https://datatracker.ietf.org/doc/html/draft-ietf-httpbis-rfc6265bis>.
