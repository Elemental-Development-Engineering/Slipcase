"""The page a person sees when a browser opens Accession at an address it does not answer to.

``HostOriginMiddleware`` returns it, with status 400, instead of the ``HOST_NOT_ALLOWED`` JSON
error for a browser navigation (``GET``/``HEAD`` whose ``Accept`` names ``text/html``). API and
XHR clients keep the JSON error.

The page is static: it never names the requested host, the base URL or the allowlist, because a
DNS-rebinding page that fetched it could read it. It loads nothing and runs no script; its one
inline ``<style>`` is allowed by hash in its own Content-Security-Policy.
"""

from __future__ import annotations

import base64
import hashlib

__all__ = ["BLOCKED_HOST_CSP", "BLOCKED_HOST_HTML", "wants_html"]

_STYLE = """
:root { color-scheme: light dark; --bg: #faf8f5; --fg: #1f1d1a; --muted: #5c574f; --line: #ddd6cc; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #171614; --fg: #f1ede6; --muted: #b5ada1; --line: #3a3631; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 1rem/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 36rem; margin: 0 auto; padding: 2.5rem 1.25rem; }
h1 { font-size: 1.5rem; line-height: 1.25; margin: 0 0 1rem; }
p, li { margin: 0 0 0.75rem; }
ul { padding-left: 1.25rem; margin: 0 0 1rem; }
.note { color: var(--muted); border-top: 1px solid var(--line); padding-top: 1rem;
  font-size: 0.9rem; }
strong { font-weight: 600; }
"""

BLOCKED_HOST_HTML = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="robots" content="noindex">
<title>Accession: this address is not set up</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
<h1>Accession does not answer to this address</h1>
<p>Accession is running, but this address is not one it has been set up to use, so it will not
open here. This keeps other websites from reaching your catalog through a borrowed address.</p>
<ul>
<li>Open Accession at the address you usually use.</li>
<li>If this address should work too, an administrator can sign in at the usual address and add
it under <strong>Settings &rarr; Other addresses</strong>. It works from the next page load,
with no restart.</li>
<li>With no address that works, add it on the server instead: in the install folder, run
<code>docker compose exec accession accession-admin hosts add NAME</code>, with this
address's name in place of NAME.</li>
</ul>
<p class="note">Accession also accepts localhost and local network addresses made of numbers,
such as 192.168.1.20 or a Tailscale 100.x.y.z address, when it answers on your network. An
install made with <code>--local-only</code> answers only on the server itself, at
localhost.</p>
</main>
</body>
</html>
"""

_STYLE_HASH = base64.b64encode(hashlib.sha256(_STYLE.encode("utf-8")).digest()).decode("ascii")

#: Nothing may load; only the page's own inline style applies.
BLOCKED_HOST_CSP = (
    f"default-src 'none'; style-src 'sha256-{_STYLE_HASH}'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)


def wants_html(method: str, accept: str | None) -> bool:
    """True for a browser navigation: ``GET``/``HEAD`` whose ``Accept`` lists ``text/html``
    (with a non-zero quality). ``*/*`` alone does not count, so API clients get JSON."""
    if method not in ("GET", "HEAD") or not accept:
        return False
    for media_range in accept.split(","):
        kind, *params = (part.strip().lower() for part in media_range.split(";"))
        if kind != "text/html":
            continue
        quality = next((p[2:].strip() for p in params if p.startswith("q=")), "1")
        try:
            if float(quality) > 0:
                return True
        except ValueError:
            return False
    return False
