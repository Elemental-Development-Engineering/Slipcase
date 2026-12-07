# Follow-ups

## Backup and restore

- A host interruption after the staged catalog receives its final name can leave an inactive
  generation on disk. Compare its name with the target of `current` before reclaiming space.
- Settings → Backups omits kept archives. Operators can list them with
  `slipcase-admin backup --list-kept`.

## Tests

- The MCP write integration tests can hit a read timeout under load.
  `backend/tests/live_http.py` dumps the thread stacks on timeout.
