"""Thin REST transport for the Accession API.

This is the seam for the later ``accessionctl mcp`` stdio bridge (M2/M6): the bridge should
import :class:`AccessionClient` and the functions in :mod:`accessionctl.operations`, and must
not depend on :mod:`accessionctl.cli` (argparse and rendering live there).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self

import httpx

from accessionctl import __version__, exit_codes

JsonObject = dict[str, Any]

REDACTED = "[REDACTED]"
_SENSITIVE_HEADERS = frozenset({"authorization", "cookie", "set-cookie", "x-csrf-token"})


def redact_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {k: (REDACTED if k.lower() in _SENSITIVE_HEADERS else v) for k, v in headers.items()}


class ApiError(Exception):
    """An error response (contract section 3) or a transport failure (status 0).

    ``sent`` is ``False`` only for a request that could not even be built (a header value httpx
    cannot encode, say): nothing left this machine, and sending it again fails the same way, so
    it is never worth retrying. A failure while sending (connection refused, timeout) keeps
    ``sent=True``: the server may be back on the next try."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        request_id: str | None = None,
        details: Any = None,
        body: JsonObject | None = None,
        retry_after: str | None = None,
        sent: bool = True,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.sent = sent
        self.status = status
        self.code = code
        self.message = message
        self.hint = hint
        self.request_id = request_id
        self.details = details
        self.body = body
        self.retry_after = retry_after

    @property
    def exit_code(self) -> int:
        return exit_codes.exit_code_for(self.status, self.code)


@dataclass(frozen=True)
class ApiResponse:
    status: int
    body: JsonObject
    request_id: str | None
    replayed: bool = False


class AccessionClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self._token = token
        self._log = log
        # No redirect following: a redirect must never carry the bearer token elsewhere.
        self._http = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            headers={
                "Accept": "application/json",
                "User-Agent": f"accessionctl/{__version__}",
            },
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _secret_forms(self) -> list[str]:
        """Every spelling of the token (and its secret part) that could land in error text."""
        token = self._token
        if not token:
            return []
        # acc_<12 public>_<43 secret>; the secret itself may contain "_" (base64url).
        parts = token.split("_", 2)
        forms = {token, parts[2]} if len(parts) == 3 and len(parts[2]) >= 8 else {token}
        for value in list(forms):
            forms.add(repr(value)[1:-1])
            forms.add(value.encode("utf-8", "backslashreplace").decode("ascii", "backslashreplace"))
            forms.add(repr(value.encode("utf-8", "backslashreplace"))[2:-1])
            forms.add(value.encode("unicode_escape").decode("ascii"))
            forms.add(json.dumps(value)[1:-1])
        # Longest first so a full token is replaced before its embedded secret part.
        return sorted((f for f in forms if len(f) >= 4), key=len, reverse=True)

    def _scrub(self, text: str) -> str:
        for form in self._secret_forms():
            text = text.replace(form, REDACTED)
        return text

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json_body: JsonObject | None = None,
        headers: Mapping[str, str] | None = None,
        text: bool = False,
        form: Mapping[str, str] | None = None,
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
    ) -> ApiResponse:
        """Send one request. ``text=True`` is for the Markdown route: the body comes back as
        ``{"text": <response text>}`` instead of parsed JSON. ``form`` and ``files``
        (``{field: (filename, bytes, content_type)}``) make a ``multipart/form-data`` body
        (image upload); they are exclusive with ``json_body``."""
        req_headers = {"Authorization": f"Bearer {self._token}", **(headers or {})}
        if text:
            req_headers["Accept"] = "text/markdown, application/json;q=0.5"
        try:
            request = self._http.build_request(
                method,
                path,
                params=params,
                json=json_body,
                data=dict(form) if form is not None else None,
                files=dict(files) if files is not None else None,
                headers=req_headers,
            )
        except (ValueError, UnicodeError) as exc:  # e.g. a header value httpx cannot encode
            raise ApiError(
                0,
                "CLIENT_TRANSPORT_ERROR",
                self._scrub(f"could not build request: {type(exc).__name__}"),
                sent=False,
            ) from None
        if self._log:
            self._log(f"> {method} {request.url}")
            for name, value in redact_headers(dict(request.headers)).items():
                self._log(f">   {name}: {value}")
        try:
            response = self._http.send(request)
        except (httpx.HTTPError, ValueError, UnicodeError) as exc:
            # Exception text can embed request headers (h11 echoes the offending value), and the
            # chained exception would print it in a traceback: scrub and do not chain.
            raise ApiError(
                0,
                "CLIENT_TRANSPORT_ERROR",
                self._scrub(f"could not reach server: {type(exc).__name__}: {exc}"),
            ) from None

        request_id = response.headers.get("X-Request-ID")
        if self._log:
            self._log(f"< {response.status_code} request_id={request_id or '-'}")
            for name, value in redact_headers(dict(response.headers)).items():
                self._log(f"<   {name}: {value}")

        parsed: Any
        try:
            parsed = response.json() if response.content else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            parsed = None

        if response.status_code >= 300:
            raise self._error_from(response, parsed, request_id)
        if text and response.status_code < 300:
            parsed = {"text": response.text}
        if not isinstance(parsed, dict):
            raise ApiError(
                response.status_code,
                "CLIENT_INVALID_RESPONSE",
                "server returned a success status with a non-JSON-object body",
                request_id=request_id,
            )
        return ApiResponse(
            status=response.status_code,
            body=parsed,
            request_id=request_id,
            replayed=response.headers.get("Idempotent-Replayed", "").lower() == "true",
        )

    def _error_from(
        self, response: httpx.Response, parsed: Any, request_id: str | None
    ) -> ApiError:
        retry_after = response.headers.get("Retry-After")
        err = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err, dict) and isinstance(err.get("code"), str):
            return ApiError(
                response.status_code,
                err["code"],
                self._scrub(str(err.get("message", ""))),
                hint=self._scrub(err["hint"]) if isinstance(err.get("hint"), str) else None,
                request_id=err.get("request_id") or request_id,
                details=err.get("details"),
                body=parsed,
                retry_after=retry_after,
            )
        return ApiError(
            response.status_code,
            f"HTTP_{response.status_code}",
            f"unexpected non-contract error response ({response.reason_phrase})",
            request_id=request_id,
            retry_after=retry_after,
        )
