"""Filesystem classification for ``$DATA_DIR`` (I-02) and the data-dir error message (R1-11)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from accession.storage import (
    DataDirError,
    classify_filesystem,
    filesystem_type,
    filesystem_warning,
)


@pytest.mark.parametrize(
    "fs_type",
    [
        "fakeowner",
        "virtiofs",
        "fuse.grpcfuse",
        "grpcfuse",
        "osxfs",
        "9p",
        "drvfs",
        "vboxsf",
        "fuse.vmhgfs-fuse",
        "prl_fs",
    ],
)
def test_docker_desktop_and_vm_shares_are_shared_folders(fs_type: str) -> None:
    assert classify_filesystem(fs_type) == "shared_folder"
    warning = filesystem_warning(Path("/data"), fs_type)
    assert warning is not None
    assert "named volume" in warning and "SQLite WAL" in warning and fs_type in warning


@pytest.mark.parametrize(
    "fs_type",
    [
        "nfs",
        "nfs4",
        "cifs",
        "smb",
        "smb3",
        "smbfs",
        "sshfs",
        "fuse.sshfs",
        "fuse",
        "fuseblk",
        "ceph",
    ],
)
def test_network_and_fuse_filesystems_are_flagged(fs_type: str) -> None:
    assert classify_filesystem(fs_type) == "network"
    warning = filesystem_warning(Path("/data"), fs_type)
    assert warning is not None and "local filesystem" in warning


@pytest.mark.parametrize("fs_type", ["ext4", "xfs", "btrfs", "zfs", "overlay", "tmpfs", "apfs"])
def test_local_filesystems_are_fine(fs_type: str) -> None:
    assert classify_filesystem(fs_type) is None
    assert filesystem_warning(Path("/data"), fs_type) is None


def test_classification_ignores_case_and_whitespace() -> None:
    assert classify_filesystem(" VirtioFS ") == "shared_folder"


def test_filesystem_type_reads_docker_desktop_mountinfo(tmp_path: Path) -> None:
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        "22 1 0:21 / / rw - overlay overlay rw\n"
        "1210 22 0:123 /Users/ada/accession /data rw,relatime - fakeowner fakeowner rw\n"
        "1211 22 0:124 / /srv\\040share rw - fuse.grpcfuse grpcfuse rw\n"
    )
    assert filesystem_type(Path("/data/db"), mountinfo) == "fakeowner"
    assert filesystem_type(Path("/srv share/x"), mountinfo) == "fuse.grpcfuse"
    assert filesystem_type(Path("/opt"), mountinfo) == "overlay"


def test_data_dir_error_names_path_ids_and_fix() -> None:
    message = str(DataDirError(Path("/data"), Path("/data/db"), "Permission denied"))
    uid, gid = os.geteuid(), os.getegid()
    assert "/data/db" in message and "Permission denied" in message
    assert f"uid {uid}" in message and f"gid {gid}" in message
    assert f"chown -R {uid}:{gid}" in message
    assert "\n" not in message
