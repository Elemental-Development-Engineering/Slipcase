"""Exit codes, exactly as defined in docs/api-contract.md section 10."""

from __future__ import annotations

OK = 0
OTHER = 1  # not defined by the contract: unexpected response, local I/O problem
USAGE = 2
AUTH = 3  # 401 / 403 (except REVIEW_REQUIRED); also a missing local credential
NOT_FOUND = 4
CONFLICT = 5  # 409 / 428
VALIDATION = 6  # 400 / 422
REVIEW_REQUIRED = 7
SERVER = 8  # 5xx, or the server could not be reached
RATE_LIMITED = 9

EXIT_CODE_HELP = """\
exit codes:
  0  success
  1  other error (unexpected response)
  2  usage error (bad flags, missing --url, unreadable input file)
  3  auth: 401/403 other than REVIEW_REQUIRED, or no token configured
  4  not found (404)
  5  conflict or precondition (409, 428)
  6  validation (400, 422)
  7  review required (403 REVIEW_REQUIRED)
  8  server error (5xx) or server unreachable
  9  rate limited (429)
"""


def exit_code_for(status: int, code: str) -> int:
    """Map an HTTP status (0 = transport failure) and error code to an exit code."""
    if code == "REVIEW_REQUIRED":
        return REVIEW_REQUIRED
    if status in (401, 403):
        return AUTH
    if status == 404:
        return NOT_FOUND
    if status in (409, 428):
        return CONFLICT
    if status in (400, 422):
        return VALIDATION
    if status == 429:
        return RATE_LIMITED
    if status == 0 or status >= 500:
        return SERVER
    return OTHER
