"""Bundle the reviewed pure-Python Joinery package in editable and installed Slipcase."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

WHEEL = "elemental_joinery-0.1.0rc2-py3-none-any.whl"
SHA256 = "885fc25d699a04b15e04c121c3bcaeea0d650b5b232e9acc3ec4a1f0b3350aed"


class JoineryBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        self.staging = tempfile.TemporaryDirectory()
        with (Path(self.root) / "vendor" / WHEEL).open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != SHA256:
                raise ValueError("Joinery wheel checksum mismatch")
            with ZipFile(source) as archive:
                for name in archive.namelist():
                    if name.startswith("joinery/") and name.endswith(".py"):
                        archive.extract(name, self.staging.name)
                    elif name.endswith(".dist-info/licenses/LICENSE"):
                        archive.extract(name, self.staging.name)
                        Path(self.staging.name, name).rename(
                            Path(self.staging.name, "joinery", "LICENSE")
                        )
        build_data["force_include"][str(Path(self.staging.name, "joinery"))] = "joinery"

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        self.staging.cleanup()
