"""The OpenAI-compatible chat-completions adapter (M7-02/M7-03, api-contract §14.1 I2, I7).

:class:`AiClient` sends one request through the shared
:class:`~slipcase.providers.http.OutboundClient` (``post_json`` under an
:class:`~slipcase.providers.http.EndpointPolicy`) and turns the answer into a validated
:class:`~slipcase.schemas.ai.AiExtraction`, or raises :class:`AiCallError` with a fixed code.

:func:`parse_completion` is the output contract: the body must be a chat completion whose first
choice carries a ``content`` string that is exactly one JSON object (no duplicate keys) matching
``AiExtraction``. A tool or function call, a refusal, anything that is not a JSON object, extra
keys, wrong types and oversized output are refused **as data**: the error names a fixed reason
and never quotes the model, and nothing is retried or sent back to the model.

The outbound client is created lazily by :class:`AiService` on the first real request, so with AI
disabled no client exists and no name is ever resolved (I16).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError

from slipcase.ai.config import AiConfig
from slipcase.ai.prompt import build_messages, extraction_schema
from slipcase.providers.http import (
    EndpointPolicy,
    OutboundClient,
    OutboundError,
    OutboundRefused,
    OutboundTimeout,
)
from slipcase.schemas.ai import AiExtraction

__all__ = [
    "CONTENT_MAX_CHARS",
    "RESPONSE_MAX_BYTES",
    "AiAnswer",
    "AiCallError",
    "AiClient",
    "AiService",
    "parse_completion",
]

log = logging.getLogger(__name__)

#: Cap on the decoded response body (the outbound client refuses more, I2).
RESPONSE_MAX_BYTES: Final = 256 * 1024
#: Cap on the model's ``content`` text.
CONTENT_MAX_CHARS: Final = 32 * 1024


class AiCallError(Exception):
    """A failed analysis: ``code`` is an ``AiErrorCode`` (api-contract §14.4)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _rejected(reason: str) -> AiCallError:
    return AiCallError(
        "ai_output_invalid",
        f"The model's answer was rejected ({reason}); nothing was staged.",
    )


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _strict_json(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_bad_constant)


def _bad_constant(_name: str) -> Any:
    raise ValueError("NaN/Infinity are not JSON")


def parse_completion(body: bytes) -> AiExtraction:
    """Validate a chat-completions response body (see the module docstring)."""
    if len(body) > RESPONSE_MAX_BYTES:
        raise _rejected("too_large")
    try:
        envelope = _strict_json(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _rejected("invalid_json") from exc
    if not isinstance(envelope, dict):
        raise _rejected("not_an_object")
    choices = envelope.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise _rejected("no_content")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict):
        raise _rejected("no_content")
    if (
        message.get("tool_calls")
        or message.get("function_call")
        or choice.get("finish_reason") in ("tool_calls", "function_call")
        or any(isinstance(c, dict) and (c.get("tool_calls") or c.get("function_call"))
               for c in choices[1:])
    ):  # fmt: skip
        raise _rejected("tool_call")
    if message.get("refusal"):
        raise _rejected("refusal")
    content = message.get("content")
    if isinstance(content, list):  # some servers send [{type: "text", text: "..."}]
        texts: list[str] = []
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "text":
                raise _rejected("not_an_object")
            text = part.get("text")
            if not isinstance(text, str):
                raise _rejected("not_an_object")
            texts.append(text)
        content = "".join(texts)
    if not isinstance(content, str) or not content.strip():
        raise _rejected("no_content")
    if len(content) > CONTENT_MAX_CHARS:
        raise _rejected("too_large")
    try:
        answer = _strict_json(content)
    except ValueError as exc:
        raise _rejected("invalid_json") from exc
    if not isinstance(answer, dict):
        raise _rejected("not_an_object")
    try:
        return AiExtraction.model_validate(answer)
    except ValidationError as exc:
        raise _rejected("schema_mismatch") from exc


@dataclass(frozen=True, slots=True)
class AiAnswer:
    extraction: AiExtraction
    response_sha256: str
    request_bytes: int
    response_bytes: int
    duration_ms: int


def _status_error(status: int, timeout: float) -> AiCallError:
    if status in (401, 403):
        return AiCallError("ai_auth_failed", f"The AI endpoint refused the credentials ({status}).")
    if status == 429:
        return AiCallError("ai_rate_limited", "The AI endpoint is rate limiting requests (429).")
    if status == 408:
        return AiCallError("ai_timeout", f"The AI endpoint did not answer within {timeout:g} s.")
    return AiCallError("ai_http_error", f"The AI endpoint answered {status}.")


class AiClient:
    """One configured endpoint. Thread-safe (it only reads ``config``)."""

    def __init__(self, config: AiConfig, http: OutboundClient) -> None:
        self.config = config
        self.http = http

    def request_body(
        self,
        *,
        image: tuple[str, bytes] | None,
        description: str | None,
        work_type: str | None,
    ) -> bytes:
        settings = self.config.settings
        response_format: dict[str, Any]
        if settings.ai_response_format == "json_object":
            response_format = {"type": "json_object"}
        else:
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": "slipcase_extraction",
                    "schema": extraction_schema(),
                    "strict": False,
                },
            }
        payload = {
            "model": self.config.model,
            "messages": build_messages(image=image, description=description, work_type=work_type),
            "temperature": 0,
            "response_format": response_format,
            "stream": False,
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def extract(
        self,
        *,
        image: tuple[str, bytes] | None = None,
        description: str | None = None,
        work_type: str | None = None,
    ) -> AiAnswer:
        config = self.config
        assert config.host is not None
        timeout = float(config.settings.ai_timeout_seconds)
        body = self.request_body(image=image, description=description, work_type=work_type)
        headers: dict[str, str] = {}
        key = config.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        started = time.monotonic()
        try:
            response = self.http.post_json(
                config.chat_url,
                policy=EndpointPolicy(host=config.host, allow_private=config.allow_private),
                body=body,
                headers=headers,
                max_bytes=RESPONSE_MAX_BYTES,
                timeout=timeout,
            )
        except OutboundTimeout as exc:
            raise AiCallError(
                "ai_timeout", f"The AI endpoint did not answer within {timeout:g} s."
            ) from exc
        except OutboundRefused as exc:
            raise AiCallError(
                "ai_refused", f"The outbound policy refused the request: {exc}"
            ) from exc
        except OutboundError as exc:
            failed = exc.status is not None and not 200 <= exc.status < 300
            if "too large" in str(exc):
                # An oversized error page is still an HTTP error, not a bad answer.
                if exc.status is not None and failed:
                    raise _status_error(exc.status, timeout) from exc
                raise _rejected("too_large") from exc
            if "content encoding" in str(exc) and failed:
                # An error page in an encoding we do not decode is still an HTTP error.
                raise _status_error(exc.status, timeout) from exc  # type: ignore[arg-type]
            if "unexpected content type" in str(exc) or "content encoding" in str(exc):
                raise _rejected("invalid_json") from exc
            if "is not valid" in str(exc) and exc.status is not None:
                # A compressed body that does not inflate: say so, never "answered 200".
                if failed:
                    raise _status_error(exc.status, timeout) from exc
                raise _rejected("invalid_encoding") from exc
            if exc.status is not None:
                raise _status_error(exc.status, timeout) from exc
            code = "ai_unreachable"
            raise AiCallError(code, f"The AI endpoint could not be reached: {exc}") from exc
        duration = int((time.monotonic() - started) * 1000)
        if not 200 <= response.status < 300:
            raise _status_error(response.status, timeout)
        extraction = parse_completion(response.content)
        return AiAnswer(
            extraction=extraction,
            response_sha256=hashlib.sha256(response.content).hexdigest(),
            request_bytes=len(body),
            response_bytes=len(response.content),
            duration_ms=duration,
        )


class AiService:
    """Builds the :class:`AiClient` on demand; ``create_app`` installs one on ``app.state.ai``.

    ``http_factory`` makes the outbound client the first time a real request is sent (never when
    AI is disabled). Tests pass a factory that returns an ``OutboundClient`` over an
    ``httpx.MockTransport`` and a fake resolver.
    """

    def __init__(self, http_factory: Callable[[], OutboundClient] | None = None) -> None:
        self._lock = threading.Lock()
        self._factory = http_factory
        self._http: OutboundClient | None = None

    def client(self, config: AiConfig) -> AiClient:
        timeout = float(config.settings.ai_timeout_seconds)
        with self._lock:
            if self._http is None:
                self._http = (
                    self._factory() if self._factory is not None
                    else OutboundClient(total_timeout=timeout)
                )  # fmt: skip
            # Each request also applies its own configured deadline.
            self._http.total_timeout = max(self._http.total_timeout, timeout)
            return AiClient(config, self._http)

    @property
    def built(self) -> bool:
        with self._lock:
            return self._http is not None

    def close(self) -> None:
        with self._lock:
            if self._http is not None:
                self._http.close()
                self._http = None
