"""First-run setup code (D26, security.md §4.1, ADR-0010 §5).

While ``users`` is empty, every boot issues a one-time code ``XXXX-XXXX-XXXX`` (Crockford base32,
12 symbols = 60 bits) from :mod:`secrets`. Only its SHA-256 is kept, in memory; the plain code is
printed once to the log in a marked banner (the log scrubber masks code-shaped strings on every
other record). A successful setup discards it; a restart issues a new one.

Input is normalised the Crockford way before comparison: case-insensitive, hyphens and spaces
ignored, ``O`` read as ``0`` and ``I``/``L`` as ``1``.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading

from joinery.auth.setup_code import CROCKFORD_ALPHABET, SetupCodeState, format_code, normalize_code

from slipcase.domain.state_machine import StateMachine
from slipcase.log import log_always

__all__ = [
    "CROCKFORD_ALPHABET",
    "SETUP_CODE_STATE_MACHINE",
    "SetupCode",
    "SetupCodeState",
    "announce",
    "format_code",
    "normalize_code",
]

log = logging.getLogger("slipcase.setup")

_SYMBOLS = 12


def announce(code: str) -> None:
    """Log the setup-code banner whatever ``LOG_LEVEL`` is (R1-20).

    With ``LOG_LEVEL=error`` a plain ``log.warning`` would be dropped and the operator would have
    no way to finish first-run setup from the log; see :func:`slipcase.log.log_always`.
    """
    log_always(
        log,
        logging.WARNING,
        "==== SLIPCASE SETUP CODE: %s ==== Open the app in a browser and enter this "
        "setup code to create the first administrator, or open <address>/setup#code=%s "
        "(where <address> is the address you use to reach Slipcase) to have it filled in. "
        "A new code is printed on every restart until setup is complete. "
        "Alternative: slipcase-admin create-admin.",
        code,
        code,
        extra={"allow_setup_code": True, "event": "setup.code_issued"},
    )


def _digest(code: str) -> bytes:
    return hashlib.sha256(code.encode("ascii")).digest()


SETUP_CODE_STATE_MACHINE = StateMachine(
    "setup code",
    {
        SetupCodeState.UNISSUED: frozenset({SetupCodeState.ISSUED, SetupCodeState.CONSUMED}),
        SetupCodeState.ISSUED: frozenset({SetupCodeState.ISSUED, SetupCodeState.CONSUMED}),
        SetupCodeState.CONSUMED: frozenset(),
    },
)


class SetupCode:
    """Holds the hash of the current code. Thread-safe; one instance per app."""

    def __init__(self) -> None:
        self._digest: bytes | None = None
        self._state = SetupCodeState.UNISSUED
        self._lock = threading.Lock()

    @property
    def state(self) -> SetupCodeState:
        return self._state

    @property
    def active(self) -> bool:
        return self._digest is not None

    @property
    def consumed(self) -> bool:
        return self._state is SetupCodeState.CONSUMED

    @property
    def issued(self) -> bool:
        """True once a code was issued in this process (even if since consumed)."""
        return self._state is not SetupCodeState.UNISSUED

    def issue(self) -> str:
        """Generate a new code, replacing any previous one; returns the plain code (log it)."""
        symbols = "".join(secrets.choice(CROCKFORD_ALPHABET) for _ in range(_SYMBOLS))
        code = format_code(symbols)
        with self._lock:
            self._state = SETUP_CODE_STATE_MACHINE.assert_transition(
                self._state, SetupCodeState.ISSUED
            )
            self._digest = _digest(code)
        return code

    def issue_and_announce(self) -> str:
        code = self.issue()
        announce(code)
        return code

    def verify(self, candidate: str) -> bool:
        """Constant-time comparison against the current code (always does the same work)."""
        normalized = normalize_code(candidate) or "0000-0000-0000-invalid"
        given = _digest(normalized)
        with self._lock:
            expected = self._digest
        reference = expected if expected is not None else _digest("no-active-setup-code")
        return hmac.compare_digest(given, reference) and expected is not None

    def discard(self) -> None:
        with self._lock:
            if self._state is not SetupCodeState.CONSUMED:
                self._state = SETUP_CODE_STATE_MACHINE.assert_transition(
                    self._state, SetupCodeState.CONSUMED
                )
                self._digest = None
