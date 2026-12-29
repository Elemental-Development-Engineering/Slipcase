# Joinery dependency

Slipcase installs local packages from [Joinery commit 3552dc137aafcb4a2cda0e4a62cae516072ee4d4](https://github.com/Elemental-Development-Engineering/Joinery/commit/3552dc137aafcb4a2cda0e4a62cae516072ee4d4).
The wheel and React tarball are covered by the [Joinery MIT license](../licenses/Joinery-MIT.txt).
Both are build inputs. The existing Compose install needs no package registry, second service or data conversion.

To verify the checkout, run `sha256sum -c joinery.sha256` from the repository root.
The uv and pnpm locks also record package integrity. For an intentional upgrade, check out
the approved upstream commit separately and run `sh scripts/package.sh /absolute/new/output`
there. Review the source, package contents and test results. Copy only the wheel and UI
tarball into their respective vendor directories, update the pins, locks, checksums and
notices, then repeat clean install and recovery tests. The UI digest identifies the actual
tarball committed here. A rebuild may produce a different digest.
