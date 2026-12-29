# Joinery dependency

Slipcase installs local packages from [Joinery commit 3552dc137aafcb4a2cda0e4a62cae516072ee4d4](https://github.com/Elemental-Development-Engineering/Joinery/commit/3552dc137aafcb4a2cda0e4a62cae516072ee4d4).
The wheel and React tarball are covered by the [Joinery MIT license](../licenses/Joinery-MIT.txt).
Both are build inputs. The existing Compose install needs no package registry, second service or data conversion.

To verify the checkout, run `sha256sum -c joinery.sha256` from the repository root.
The Hatch build hook verifies the wheel SHA-256 and bundles its Python modules and
license into both editable installs and the production wheel. This private package has
no PyPI entry. Its four required dependencies (Alembic, argon2-cffi, Pydantic and
SQLAlchemy) are direct Slipcase dependencies in the audited uv lock. Review upstream
Requires-Dist entries on every upgrade. The pnpm lock records UI tarball integrity. For an intentional upgrade, check out
the approved upstream commit separately and run `sh scripts/package.sh /absolute/new/output`
there. Review the source, package contents and test results. Copy only the wheel and UI
tarball into their respective vendor directories, update the build hook, pins, locks, checksums and
notices, then repeat clean install and recovery tests. The UI digest identifies the actual
tarball committed here. A rebuild may produce a different digest.

## Integration boundaries

Joinery supplies SQLite write modes, durable filesystem operations, readiness probes,
the error envelope, password and session primitives, sponsored scope resolution and
versioned command fingerprints. Slipcase retains one Alembic history, its catalog and
person permissions, the 12-character public ID in each `slp_` token, and the existing
REST, MCP and CLI operations. A proposal decision and index updates still use the
same transaction as the catalog change. The maintenance gate protects staged image
writes and backups. Restore promotes the database and images together.

Use a real directory for `DATA_DIR`. The managed `current` link inside it still selects
the active generation. Start a new instance through the normal installer and owner
claim. For a pre-release test instance, finish outstanding writes before switching
builds. See [idempotency](api-contract.md#5-idempotency-d17) for retry behavior.
