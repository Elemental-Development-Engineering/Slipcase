"""Exercise the release bootstrapper without network access or a Docker daemon."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STUBS = ROOT / "scripts" / "installer_stubs"
RELEASE_URL = "https://github.com/Elemental-Development-Engineering/Slipcase/releases"


class InstallerTests:
    """Use an isolated PATH so missing tools and bundle-only installs are easy to exercise."""

    shell: str

    def setUp(self):
        shell = shutil.which(self.shell)
        if not shell:
            self.skipTest(f"{self.shell} is unavailable")
        self.shell_path = shell
        scratch = tempfile.TemporaryDirectory(prefix="slipcase-installer-")
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name).resolve()
        self.bin = self.work / "bin"
        self.calls = self.work / "calls"
        self.home = self.work / "home"
        self.release = self.work / "release bundle"
        for directory in (self.bin, self.calls, self.home, self.release):
            directory.mkdir()
        self.target = self.home / "slipcase"
        self.install = self.work / "install.sh"
        shutil.copyfile(ROOT / "install.sh", self.install)
        for utility in ("awk", "cat", "cp", "find", "grep", "id", "install", "ln", "mkdir", "mktemp",
                        "mv", "rm", "sed", "tail"):
            (self.bin / utility).symlink_to(shutil.which(utility))
        sum_tool = shutil.which("sha256sum") or shutil.which("shasum")
        (self.bin / Path(sum_tool).name).symlink_to(sum_tool)
        for name, stub in (("docker", "docker"), ("curl", "download")):
            self.add_stub(name, stub)
        self.platform("Linux", "x86_64")
        self.env = {
            "PATH": str(self.bin),
            "HOME": str(self.home),
            "TMPDIR": str(self.work),
            "CALLS": str(self.calls),
            "RELEASE": str(self.release),
        }
        self.compose_text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.compose_asset.write_text(self.compose_text, encoding="utf-8")
        self.image_tar = self.release / "image.tar.gz"
        self.image_tar.write_bytes(b"pretend Docker image archive")
        self.write_checksums()

    @property
    def compose_asset(self):
        return self.release / "compose.yaml"

    def add_stub(self, name, stub):
        shutil.copyfile(STUBS / stub, self.bin / name)
        (self.bin / name).chmod(0o755)

    def platform(self, os_name, machine):
        uname = self.bin / "uname"
        uname.write_text(
            f'#!/bin/sh\ncase "$1" in -s) echo {os_name} ;; -m) echo {machine} ;; esac\n',
            encoding="utf-8",
        )
        uname.chmod(0o755)

    def write_checksums(self, *extra):
        entries = ["compose.yaml", self.image_tar.name]
        manifest = [
            f"{hashlib.sha256((self.release / name).read_bytes()).hexdigest()}  {name}\n"
            for name in entries
        ]
        (self.release / "SHA256SUMS").write_text("".join([*manifest, *extra]), encoding="utf-8")

    def add_host_cli(self, name):
        asset = self.release / name
        asset.write_bytes(b"verified host CLI fixture")
        self.write_checksums(f"{hashlib.sha256(asset.read_bytes()).hexdigest()}  {name}\n")
        return asset

    def run_install(self, *args, answer="", **env):
        options = {}
        if os.getuid() == 0:
            # The bootstrapper refuses root. Run it as nobody when the test runner is root.
            for directory, children, files in os.walk(self.work):
                for name in [*children, *files]:
                    os.chown(Path(directory) / name, 65534, 65534, follow_symlinks=False)
            os.chown(self.work, 65534, 65534)
            options = {"user": 65534, "group": 65534}
        return subprocess.run(
            [self.shell_path, str(self.install), *map(str, args)],
            cwd=self.work,
            env={**self.env, **env},
            input=answer,
            text=True,
            capture_output=True,
            timeout=10,
            **options,
        )

    def log(self, name):
        path = self.calls / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_failure(self, result, message):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)

    def assert_unstarted(self):
        self.assertNotIn("[up]", self.log("docker"))
        self.assertNotIn("[load]", self.log("docker"))

    def read_env(self, directory=None):
        path = (directory or self.target) / ".env"
        return dict(line.split("=", 1) for line in path.read_text().splitlines())

    def test_fresh_install(self):
        result = self.run_install("--yes")
        self.assert_success(result)
        self.assertEqual(
            self.read_env(),
            {
                "COMPOSE_PROJECT_NAME": "slipcase",
                "PUID": str(os.getuid() or 65534),
                "PGID": str(os.getgid() if os.getuid() else 65534),
                "SLIPCASE_BIND": "0.0.0.0",
                "SLIPCASE_HTTP_PORT": "8080",
            },
        )
        self.assertEqual((self.target / "compose.yaml").read_text(), self.compose_text)
        for path, mode in {"": 0o700, "data": 0o700, "backups": 0o750, ".env": 0o600}.items():
            self.assertEqual(stat.S_IMODE((self.target / path).stat().st_mode), mode, path)
        self.assertIn(f"{RELEASE_URL}/latest/download/compose.yaml", self.log("download"))
        self.assertIn(
            f"[compose][-p][slipcase][--project-directory][{self.target}]"
            f"[-f][{self.target}/compose.yaml][up][-d][--pull][missing]",
            self.log("docker"),
        )
        self.assertIn("/readyz", self.log("probe"))
        self.assertIn("http://127.0.0.1:8080/setup#code=ABCD-1234-EFGH", result.stdout)
        self.assertIn("docker compose exec slipcase slipcase-admin doctor", result.stdout)
        self.assertIn("Settings → Agents", result.stdout)
        self.assertEqual({p.name for p in self.target.iterdir()}, {".env", "data", "backups", "compose.yaml"})

    def test_custom_options(self):
        target = self.work / "separate catalog"
        result = self.run_install("--yes", "--dir", target.name, "--name", "library-lab",
                                  "--port", 18090, "--local-only", "--version", "1.2.3-rc.1")
        self.assert_success(result)
        env = self.read_env(target)
        self.assertEqual(env["COMPOSE_PROJECT_NAME"], "library-lab")
        self.assertEqual(env["SLIPCASE_BIND"], "127.0.0.1")
        self.assertEqual(env["SLIPCASE_HTTP_PORT"], "18090")
        self.assertIn(f"{RELEASE_URL}/download/v1.2.3-rc.1/", self.log("download"))
        self.assertIn("tailscale serve --bg http://127.0.0.1:18090", result.stdout)

    def test_explicit_bind_and_tag(self):
        result = self.run_install("--yes", "--bind", "::1", "--version", "v1.2.3")
        self.assert_success(result)
        self.assertEqual(self.read_env()["SLIPCASE_BIND"], "[::1]")
        self.assertIn("http://[::1]:8080/setup#code=", result.stdout)
        self.assertIn(f"{RELEASE_URL}/download/v1.2.3/", self.log("download"))

    def test_bundle_needs_no_http_client(self):
        (self.bin / "curl").unlink()
        self.add_host_cli("slipcase-linux-arm64")
        (self.release / "slipcase-linux-amd64").write_bytes(b"unlisted executable")
        result = self.run_install("--yes", "--bundle", self.release.name)
        self.assert_success(result)
        self.assertFalse((self.target / "slipcase").exists())
        self.assertIn("docker compose ps", result.stdout)
        self.assertNotIn("./slipcase status", result.stdout)
        self.assertEqual(self.log("download"), "")
        load, up = (self.log("docker").index(cmd) for cmd in ("[load]", "[up]"))
        self.assertLess(load, up)
        self.assertIn("[up][-d][--pull][never]", self.log("docker"))

    def test_verified_host_cli_install(self):
        for os_name, machine, asset_name, use_bundle in (
            ("Linux", "x86_64", "slipcase-linux-amd64", False),
            ("Darwin", "arm64", "slipcase-darwin-arm64", True),
        ):
            with self.subTest(asset=asset_name):
                self.platform(os_name, machine)
                asset = self.add_host_cli(asset_name)
                target = self.work / f"install {os_name}"
                options = ("--bundle", self.release) if use_bundle else ("--version", "v1.2.3")
                before = self.log("download")
                result = self.run_install("--yes", "--dir", target, *options)
                self.assert_success(result)
                binary = target / "slipcase"
                self.assertEqual(binary.read_bytes(), asset.read_bytes())
                self.assertEqual(stat.S_IMODE(binary.stat().st_mode), 0o755)
                self.assertIn(str(binary), result.stdout)
                for command in ("status", "update", "backup", "restore", "doctor", "uninstall"):
                    self.assertIn(f"./slipcase {command} ", result.stdout)
                if use_bundle:
                    self.assertEqual(self.log("download"), before)
                else:
                    self.assertIn(f"{RELEASE_URL}/download/v1.2.3/{asset_name}", self.log("download"))

    def test_host_cli_replaces_existing_binary_atomically(self):
        previous = self.work / "previous-slipcase"
        previous.write_bytes(b"old host CLI fixture")
        self.target.mkdir(mode=0o700)
        binary = self.target / "slipcase"
        os.link(previous, binary)
        asset = self.add_host_cli("slipcase-linux-amd64")
        self.assert_success(self.run_install("--yes"))
        self.assertEqual(binary.read_bytes(), asset.read_bytes())
        self.assertEqual(previous.read_bytes(), b"old host CLI fixture")

    def test_host_cli_checksum_mismatch(self):
        asset = self.add_host_cli("slipcase-linux-amd64")
        asset.write_bytes(b"tampered")
        for args in ((), ("--bundle", self.release)):
            with self.subTest(args=args):
                result = self.run_install("--yes", *args)
                self.assert_failure(result, f"checksum mismatch for {asset.name}")
                self.assertFalse(self.target.exists())
                self.assert_unstarted()

    def test_uncompressed_bundle(self):
        original = self.image_tar
        self.image_tar = self.release / "image.tar"
        original.rename(self.image_tar)
        self.write_checksums()
        self.assert_success(self.run_install("--yes", "--bundle", self.release))
        self.assertIn("/image.tar]", self.log("docker"))

    def test_wget_follows_only_https(self):
        (self.bin / "curl").unlink()
        self.add_stub("wget", "download")
        result = self.run_install("--yes", REDIRECT="downgrade")
        self.assert_failure(result, "could not download SHA256SUMS")
        self.assertNotIn("[http:", self.log("download"))
        self.assert_unstarted()
        self.assert_success(self.run_install("--yes", REDIRECT="secure"))
        self.assertIn("[https://example.invalid/compose.yaml]", self.log("download"))

    def test_checksum_mismatch(self):
        self.compose_asset.write_text("tampered\n")
        self.assert_failure(self.run_install("--yes"), "checksum mismatch for compose.yaml")
        self.assertFalse(self.target.exists())
        self.assert_unstarted()

    def test_bundle_image_checksum_mismatch(self):
        self.image_tar.write_bytes(b"tampered")
        result = self.run_install("--yes", "--bundle", self.release)
        self.assert_failure(result, "checksum mismatch for image.tar.gz")
        self.assertFalse(self.target.exists())
        self.assert_unstarted()

    def test_manifest_cannot_reference_other_files_or_duplicate_entries(self):
        outside = self.work / "outside"
        outside.write_text("untouched")
        self.write_checksums("1234  ../outside\n", "abcd  compose.yaml\n")
        result = self.run_install("--yes")
        self.assert_failure(result, "checksum mismatch for compose.yaml")
        self.assertEqual(outside.read_text(), "untouched")
        self.assert_unstarted()

    def test_rerun_preserves_settings_catalog_backups_and_override(self):
        result = self.run_install("--yes", "--name", "custom", "--port", 18090)
        self.assert_success(result)
        env = self.target / ".env"
        with env.open("a") as stream:
            stream.write('BASE_URL="https://home.example"\n')
        data = self.target / "data" / "saved"
        backup = self.target / "backups" / "saved.zip"
        override = self.target / "compose.override.yaml"
        saved = {path: path.read_bytes() for path in (env,)}
        for path in (data, backup, override):
            path.write_text(f"existing {path.name}\n")
            saved[path] = path.read_bytes()
        self.compose_asset.write_text(self.compose_text + "\n# new release\n")
        self.write_checksums()
        result = self.run_install("--yes", "--port", 18100, "--local-only", SETUP="claimed")
        self.assert_success(result)
        self.assertIn("http://127.0.0.1:18090", result.stdout)
        self.assertNotIn("/setup#code=", result.stdout)
        for path, contents in saved.items():
            self.assertEqual(path.read_bytes(), contents)
        self.assertEqual((self.target / "compose.yaml").read_text(), self.compose_asset.read_text())
        self.assertIn(f"[-p][custom][--project-directory][{self.target}]", self.log("docker"))
        self.assertIn(f"[-f][{override}][up]", self.log("docker"))
        result = self.run_install("--yes", "--name", "duplicate")
        self.assert_failure(result, "--name differs")

    def test_darwin_uses_docker_volume(self):
        self.platform("Darwin", "arm64")
        self.assert_success(self.run_install("--yes"))
        config = self.target / "compose.override.yaml"
        self.assertIn("slipcase-data:/data", config.read_text())
        self.assertEqual(self.read_env()["PUID"], "65532")
        self.assertEqual(self.read_env()["PGID"], "65532")
        self.assertTrue((self.target / "data").is_dir())
        self.assertIn(f"[-f][{config}][up]", self.log("docker"))
        self.assert_success(self.run_install("--yes"))

    def test_rootless_runs_unprivileged(self):
        self.assert_success(self.run_install("--yes", ENGINE="Linux [name=rootless]"))
        self.assertEqual(self.read_env()["PUID"], "65532")
        self.assertEqual(self.read_env()["PGID"], "65532")
        self.assertIn("[--entrypoint][chown]", self.log("docker"))

    def test_darwin_refuses_to_adopt_existing_volume(self):
        self.platform("Darwin", "arm64")
        result = self.run_install("--yes", OTHER_VOLUME="slipcase_slipcase-data")
        self.assert_failure(result, "volume for slipcase already exists")
        self.assert_unstarted()

    def test_help_and_bad_flags(self):
        result = self.run_install("--help", ENGINE_EXIT="1")
        self.assert_success(result)
        self.assertIn("Usage:", result.stdout)
        cases = (
            (("--no-tailscale",), "unknown option"),
            (("--dir", "--yes"), "needs a value"),
            (("--port", "65536"), "invalid port"),
            (("--port", "1\nOTHER=1"), "invalid port"),
            (("--name", "BadName"), "invalid project name"),
            (("--bind", "0.0.0.0:80#"), "invalid IPv6"),
            (("--version", "../../remote"), "invalid release tag"),
            (("--version", "1.2.3", "--bundle", "."), "choose either"),
        )
        for args, error in cases:
            with self.subTest(args=args):
                self.assert_failure(self.run_install(*args), error)
        self.assertEqual(self.log("docker"), "")

    def test_confirmation(self):
        self.assert_failure(self.run_install(answer="no\n"), "cancelled")
        self.assertFalse(self.target.exists())
        self.assert_success(self.run_install(answer="y\n"))

    def test_daemon_version_and_platform_guards(self):
        self.assert_failure(self.run_install("--yes", ENGINE_EXIT="1"), "cannot reach the Docker daemon")
        self.assert_failure(self.run_install("--yes", ENDPOINT="ssh://docker.example"), "local Docker daemon")
        self.assert_failure(self.run_install("--yes", COMPOSE_VERSION="v2.23.9"), "Compose 2.24+")
        self.platform("Linux", "i686")
        self.assert_failure(self.run_install("--yes"), "amd64 or arm64")
        self.platform("FreeBSD", "amd64")
        self.assert_failure(self.run_install("--yes"), "Linux or macOS")
        self.assert_unstarted()

    def test_symlinked_targets_are_refused(self):
        self.add_host_cli("slipcase-linux-amd64")
        real = self.work / "outside"
        real.mkdir()
        self.target.symlink_to(real, target_is_directory=True)
        self.assert_failure(self.run_install("--yes"), "expected a real directory")
        self.target.unlink()
        self.target.mkdir(mode=0o700)
        for folder in ("data", "backups", ".env", "compose.yaml", "compose.override.yaml", "slipcase"):
            with self.subTest(folder=folder):
                path = self.target / folder
                path.symlink_to(real / "missing")
                self.assert_failure(self.run_install("--yes"), str(path))
                path.unlink()
        self.assertEqual(list(real.iterdir()), [])
        self.assert_unstarted()

    def test_existing_project_elsewhere_is_refused(self):
        self.assert_failure(self.run_install("--yes", OTHER_PROJECT="/elsewhere"), "another directory")
        self.assertFalse((self.target / "compose.yaml").exists())
        self.assert_unstarted()

    def test_existing_missing_data_is_not_recreated(self):
        self.assert_success(self.run_install("--yes"))
        (self.target / "data").rmdir()
        self.assert_failure(self.run_install("--yes"), "data directory is missing")
        self.assertFalse((self.target / "data").exists())

    def test_readiness_failure(self):
        result = self.run_install("--yes", READY="0")
        self.assert_failure(result, "did not become ready")
        self.assertNotIn("is ready at", result.stdout)


class TestSh(InstallerTests, unittest.TestCase):
    shell = "sh"


class TestDash(InstallerTests, unittest.TestCase):
    shell = "dash"
