"""Keep the vendored foundation and its public dependency audit in sync."""

import hashlib
import tomllib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

import joinery
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[3]


def test_package_receipt_and_runtime_dependencies() -> None:
    paths = []
    for line in (ROOT / "joinery.sha256").read_text().splitlines():
        digest, relative = line.split()
        package = ROOT / relative
        assert hashlib.sha256(package.read_bytes()).hexdigest() == digest
        paths.append(package)
    assert sorted(p.suffix for p in paths) == [".tgz", ".whl"]

    wheel = next(p for p in paths if p.suffix == ".whl")
    with ZipFile(wheel) as archive:
        metadata = next(p for p in archive.namelist() if p.endswith(".dist-info/METADATA"))
        headers = BytesParser().parsebytes(archive.read(metadata))
        assert headers["Version"] == joinery.__version__
        assert (
            archive.read("joinery/fs.py") == Path(joinery.__file__).with_name("fs.py").read_bytes()
        )

    project = tomllib.loads((ROOT / "backend/pyproject.toml").read_text())["project"]
    direct = {Requirement(dep).name for dep in project["dependencies"]}
    locked = tomllib.loads((ROOT / "backend/uv.lock").read_text())["package"]
    versions = {pkg["name"]: pkg["version"] for pkg in locked}
    for raw in headers.get_all("Requires-Dist", []):
        req = Requirement(raw)
        if req.marker is None or req.marker.evaluate():
            assert req.name in direct
            assert versions[req.name] in req.specifier
