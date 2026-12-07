"""Hermetic tests for install.sh (the installer and the `accession` helper).

Each test runs the real script under every POSIX shell available here (/bin/sh, dash) with a
PATH that holds only stub commands (scripts/installer_stubs/ plus small ones written below:
uname, id, ss, hostname, ip, route, ipconfig, sudo, sleep) and the few real text tools the script
is allowed to use. Stubs record every call in $STUB_STATE/calls and take their behaviour from
files in $STUB_STATE, so nothing touches Docker, the network, Tailscale or the real home
directory.

    python3 -m unittest scripts/test_install_sh.py -v      # also part of `make test-scripts`
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = ROOT / "install.sh"
STUBS = Path(__file__).resolve().parent / "installer_stubs"
#: The release this checkout pins (compose.yaml's image line): what a fresh install reports.
_PIN = re.search(r"^\s*image:\s*(\S+)", (ROOT / "compose.yaml").read_text(), re.M)
assert _PIN, "compose.yaml has no image line"
IMAGE = _PIN.group(1)
VERSION = IMAGE.rsplit(":", 1)[1]

#: Real tools the script may use. Anything else it calls fails the tests ("not found").
REAL_TOOLS = (
    "awk", "sed", "grep", "tr", "cut", "head", "tail", "cat", "mv", "cp", "rm", "mkdir",
    "chmod", "chown", "ls", "dirname", "basename", "mktemp", "paste", "readlink", "ln", "df",
    "wc", "sort", "env", "tar", "touch", "true", "rmdir", "ps", "od",
)  # fmt: skip
SHA_TOOLS = ("sha256sum", "shasum")
COMPOSE_PIN = re.compile(r"^docker compose (?:(?:-p|--project-directory|-f|--env-file) \S+ )*")
REAL_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"

SMALL_STUBS = {
    "uname": """
case "$1" in
  -s) cat "$STUB_STATE/os" 2>/dev/null || echo Linux ;;
  -m) cat "$STUB_STATE/arch" 2>/dev/null || echo x86_64 ;;
  -n) echo garage-agent ;;
  *) echo Linux ;;
esac""",
    "id": """
u="${SUDO_STUB_USER:-}"
case "$1" in
  -u)
    if [ -n "${2:-}" ]; then
      [ -f "$STUB_STATE/nouser_$2" ] && { echo "id: '$2': no such user" >&2; exit 1; }
      cat "$STUB_STATE/uid_$2" 2>/dev/null || echo 1001
    elif [ -n "$u" ]; then cat "$STUB_STATE/uid_$u" 2>/dev/null || echo 1001
    else cat "$STUB_STATE/uid" 2>/dev/null || echo 1000; fi ;;
  -g) cat "$STUB_STATE/gid" 2>/dev/null || echo 1000 ;;
  -un) echo "${u:-tester}" ;;
  -nG) g="${2:-${u:-tester}}"; cat "$STUB_STATE/groups_$g" 2>/dev/null || echo "$g" ;;
  *) echo "uid=1000(tester) gid=1000(tester)" ;;
esac""",
    "ss": """
echo "State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process"
for p in $(cat "$STUB_STATE/listen_ports" 2>/dev/null); do
  echo "LISTEN 0      4096         0.0.0.0:$p        0.0.0.0:*"
done""",
    "hostname": """
case "${1:-}" in
  -I) echo "192.168.1.20 172.17.0.1 100.101.102.103" ;;
  *) cat "$STUB_STATE/hostname" 2>/dev/null || echo garage-agent ;;
esac""",
    # `ip route get`: the source address of the default route ($STUB_STATE/route_src, e.g. a VPN
    # exit node's); `ip -o addr`: every interface's address.
    "ip": """
case "$*" in
  *route*) echo "1.1.1.1 via 192.168.1.1 dev eth0 src $(cat "$STUB_STATE/route_src" 2>/dev/null || echo 192.168.1.20) uid 1000" ;;
  *addr*) cat "$STUB_STATE/ip_addrs" 2>/dev/null || printf '%s\\n' \\
    "2: eth0    inet 192.168.1.20/24 brd 192.168.1.255 scope global dynamic eth0" \\
    "3: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0" \\
    "5: tailscale0    inet 100.101.102.103/32 scope global tailscale0" ;;
esac""",
    "route": 'printf "   route to: default\\n  interface: en0\\n"',
    "ipconfig": '[ "$2" = en0 ] && echo 192.168.1.30',
    "sleep": ":",
    # `mount` (where there is no /proc/self/mountinfo): $STUB_STATE/mounts, "dev on PATH type ..."
    "mount": '[ -f "$STUB_STATE/mount_fails" ] && exit 1; cat "$STUB_STATE/mounts" 2>/dev/null; true',
    # `date -u +%Y%m%dT%H%M%SZ`: a fixed "now" ($STUB_STATE/now), 2.5 days after the first backup.
    "date": 'cat "$STUB_STATE/now" 2>/dev/null || echo 20260103T120000Z',
    # sudo_ok: allowed without a password; sudo_password: `sudo -v` (a typed password) allows
    # it from then on. `-u ACCOUNT` runs as the agent's account: HOME is $STUB_STATE/home_ACCOUNT,
    # SUDO_STUB_USER names it (for id, docker), and ls/cat refuse the install's data/ and .env
    # unless readable_ACCOUNT exists. Inside, `sudo` works only with nopasswd_ACCOUNT.
    "sudo": """
validate=0
user=root
while [ $# -gt 0 ]; do
  case "$1" in
    -v) validate=1 ;;
    -u) user="$2"; shift ;;
    --) shift; break ;;
    -*) ;;
    *) break ;;
  esac
  shift
done
if [ -n "${SUDO_STUB_USER:-}" ]; then
  [ -f "$STUB_STATE/nopasswd_$SUDO_STUB_USER" ] && exec "$@"
  echo "sudo: a password is required" >&2; exit 1
fi
if [ ! -f "$STUB_STATE/sudo_ok" ] && [ ! -f "$STUB_STATE/sudo_cached" ]; then
  if [ "$validate" = 1 ] && [ -f "$STUB_STATE/sudo_password" ]; then : >"$STUB_STATE/sudo_cached"; exit 0; fi
  echo "sudo: a password is required" >&2; exit 1
fi
[ "$validate" = 1 ] && exit 0
if [ "$user" != root ]; then
  HOME="$STUB_STATE/home_$user"
  mkdir -p "$HOME"
  SUDO_STUB_USER="$user"
  PATH="$STUB_USERBIN:$PATH"
  export HOME SUDO_STUB_USER PATH
fi
SUDO_STUB=1 exec "$@\"""",
}


def available_shells() -> list[str]:
    shells = ["/bin/sh"]
    dash = shutil.which("dash", path=REAL_PATH)
    if dash and os.path.realpath(dash) != os.path.realpath("/bin/sh"):
        shells.append(dash)
    # BusyBox ash (Alpine, many NAS systems), when installed: run through a `busybox sh` wrapper
    # so the cases call it like any other shell. The tools stay the whitelisted host ones.
    busybox = shutil.which("busybox", path=REAL_PATH)
    if busybox:
        wrapper = Path(tempfile.mkdtemp(prefix="installer-busybox-")) / "busybox"
        wrapper.write_text(f'#!/bin/sh\nexec "{busybox}" sh "$@"\n')
        wrapper.chmod(0o755)
        shells.append(str(wrapper))
    return shells


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Sandbox:
    """One hermetic run environment: stub PATH, fake HOME, stub state, fake release."""

    def __init__(self, shell: str, tmp: Path) -> None:
        self.shell = shell
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.state = tmp / "state"
        self.home = tmp / "home"
        self.release = tmp / "release"
        for d in (self.bin, self.state, self.home, self.release, tmp / "tmp"):
            d.mkdir(parents=True)
        for tool in REAL_TOOLS + SHA_TOOLS:
            real = shutil.which(tool, path=REAL_PATH)
            if real:
                (self.bin / tool).symlink_to(real)
        (self.bin / "sh").symlink_to(shell)  # `sh -c` (as the agent's account) runs the same shell
        for name in ("docker", "curl", "wget", "tailscale", "_admin_tokens", "_accessionctl"):
            self._stub(name, (STUBS / name).read_text())
        # ls and cat as an agent's account: the install's data/ and .env are not readable.
        self.userbin = tmp / "userbin"
        self.userbin.mkdir()
        for tool in ("ls", "cat"):
            real = shutil.which(tool, path=REAL_PATH)
            wrapper = self.userbin / tool
            wrapper.write_text(
                "#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in */accession/data | */accession/.env)\n"
                '  [ -f "$STUB_STATE/readable_$SUDO_STUB_USER" ] || { echo "$a: Permission denied" >&2; exit 1; } ;;\n'
                f'esac; done\nexec {real} "$@"\n'
            )
            wrapper.chmod(0o755)
        # The client bundle `accession-admin clients export` streams out of the image.
        clients = self.state / "clients"
        (clients / "wheels").mkdir(parents=True)
        (clients / "accessionctl-1.0.0rc1-py3-none-any.whl").write_bytes(b"wheel")
        (clients / "wheels" / "httpx-0.28.1-py3-none-any.whl").write_bytes(b"dep")
        (clients / "agent-skill" / "accession").mkdir(parents=True)
        (clients / "agent-skill" / "accession" / "SKILL.md").write_text("# Accession skill\n")
        for name, body in SMALL_STUBS.items():
            self._stub(name, f"#!/bin/sh\nprintf '{name} %s\\n' \"$*\" >>\"$STUB_STATE/calls\"\n{body}\n")
        shutil.copy(self.bin / "curl", self.bin / "_curl")
        (self.state / "release_dir").write_text(str(self.release))
        (self.state / "mountinfo").write_text("")
        self.make_release(self.release)
        self.dir = self.home / "accession"

    def _stub(self, name: str, text: str) -> None:
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    def remove_tool(self, name: str) -> None:
        (self.bin / name).unlink()

    def add_stub(self, name: str) -> None:
        """An optional stub from installer_stubs/ (uv, python3) on PATH."""
        self._stub(name, (STUBS / name).read_text())

    def agent_home(self, account: str = "hermes") -> Path:
        return self.state / f"home_{account}"

    def secrets(self) -> list[str]:
        """Every token secret the stub server has issued."""
        path = self.state / "tokens"
        if not path.exists():
            return []
        return [line.split("|")[3] for line in path.read_text().splitlines() if line]

    def token_status(self, name: str) -> list[str]:
        path = self.state / "tokens"
        lines = path.read_text().splitlines() if path.exists() else []
        return [ln.split("|")[1] for ln in lines if ln.split("|")[0] == name]

    def set(self, name: str, value: str = "") -> None:
        (self.state / name).write_text(value)

    def make_release(self, where: Path, *, with_installer: bool = True) -> None:
        shutil.copy(ROOT / "compose.yaml", where / "compose.yaml")
        shutil.copy(ROOT / ".env.example", where / ".env.example")
        names = ["compose.yaml", ".env.example"]
        if with_installer:
            shutil.copy(INSTALL_SH, where / "install.sh")
            names.append("install.sh")
        lines = [f"{sha256(where / n)}  {n}\n" for n in names]
        (where / "SHA256SUMS").write_text("".join(lines))

    def make_bundle(self) -> Path:
        bundle = self.tmp / "accession-1.0.0-rc.1-amd64"
        bundle.mkdir()
        (bundle / "image.tar.gz").write_bytes(b"not really an image")
        shutil.copy(ROOT / "compose.yaml", bundle / "compose.yaml")
        shutil.copy(ROOT / ".env.example", bundle / ".env.example")
        shutil.copy(INSTALL_SH, bundle / "install.sh")
        names = ["image.tar.gz", "compose.yaml", ".env.example", "install.sh"]
        (bundle / "SHA256SUMS").write_text("".join(f"{sha256(bundle / n)}  {n}\n" for n in names))
        return bundle

    def env(self, tty: str | None) -> dict[str, str]:
        tty_path = self.tmp / "tty"
        if tty is None:
            tty_file = str(self.tmp / "no-such-tty")
        else:
            tty_path.write_text(tty)
            tty_file = str(tty_path)
        return {
            "PATH": str(self.bin),
            "HOME": str(self.home),
            "TMPDIR": str(self.tmp / "tmp"),
            "STUB_STATE": str(self.state),
            "STUB_BIN": str(self.bin),
            "ACCESSION_TTY": tty_file,
            "ACCESSION_READY_TIMEOUT": "5",
            "ACCESSION_SLOW_TIMEOUT": "0",  # no watchdog: the sleep stub returns at once
            "ACCESSION_DOCKER_SOCKET": str(self.tmp / "docker.sock"),
            "STUB_USERBIN": str(self.userbin),
            "LC_ALL": "C",
            # Linux's mount table, faked the same on every host: $STUB_STATE/mountinfo.
            "ACCESSION_MOUNTINFO": str(self.state / "mountinfo"),
        }

    def run(
        self,
        *args: str,
        tty: str | None = None,
        script: Path | None = None,
        pipe: bool = False,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        script = script or INSTALL_SH
        env = {**self.env(tty), **(extra_env or {})}
        if pipe:  # curl ... | sh -s -- ARGS
            return subprocess.run(
                [self.shell, "-s", "--", *args],
                input=script.read_text(),
                capture_output=True,
                text=True,
                env=env,
                cwd=self.tmp,
                timeout=120,
            )
        res = subprocess.run(
            [self.shell, str(script), *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=self.tmp,
            timeout=120,
            stdin=subprocess.DEVNULL,
        )
        self.wait_for_oneoffs()
        return res

    def wait_for_oneoffs(self) -> None:
        """A helper killed while the stub (a one-off container, or any Docker call) ran leaves
        that call running until it ends, as Docker does: wait for it, as a person would, before
        the next command. Each live.* file holds the stub's pid; one whose process is gone
        (killed before its own clean-up) is cleared."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            alive = False
            for f in self.state.glob("live.*"):
                try:
                    pid = int(f.read_text().strip() or "0")
                    if pid:
                        os.kill(pid, 0)
                    alive = True
                except (ValueError, ProcessLookupError, FileNotFoundError):
                    f.unlink(missing_ok=True)
                except PermissionError:
                    alive = True
            if not alive:
                return
            time.sleep(0.02)

    def helper(
        self, *args: str, tty: str | None = None, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return self.run(*args, tty=tty, script=self.dir / "accession", extra_env=extra_env)

    def fake_data_owner(self, uid: int, gid: int) -> None:
        """`ls -nd .../data` (and what is in it) reports UID:GID (a test cannot make a root-owned
        directory); data/locks reports $STUB_STATE/locks_owner when it is there."""
        real = shutil.which("ls", path=REAL_PATH)
        (self.bin / "ls").unlink()
        self._stub(
            "ls",
            '#!/bin/sh\nfor a in "$@"; do last="$a"; done\n'
            'case "$1 $last" in "-nd "*/data/locks) [ -f "$STUB_STATE/locks_owner" ] && { o="$(cat "$STUB_STATE/locks_owner")"\n'
            '  echo "drwx------  2 ${o% *}  ${o#* }  64 Jan  1 00:00 $last"; exit 0; }\n'
            '  o="$(cat "$STUB_STATE/data_owner")"; echo "drwx------  2 ${o% *}  ${o#* }  64 Jan  1 00:00 $last"; exit 0 ;;\n'
            '  "-nd "*/data | "-nd "*/data/*) o="$(cat "$STUB_STATE/data_owner")"\n'
            '  echo "drwx------  2 ${o% *}  ${o#* }  64 Jan  1 00:00 $last"; exit 0 ;;\n'
            '  "-nd "*/backups) [ -f "$STUB_STATE/backups_owner" ] && { o="$(cat "$STUB_STATE/backups_owner")"\n'
            '  echo "drwxr-x---  2 ${o% *}  ${o#* }  64 Jan  1 00:00 $last"; exit 0; } ;; esac\n'
            f'exec {real} "$@"\n',
        )
        self.set("data_owner", f"{uid} {gid}")

    def set_release_image(self, image: str, *, where: Path | None = None) -> None:
        """Rewrite the image line of the fake release's compose.yaml (and its checksum)."""
        where = where or self.release
        compose = where / "compose.yaml"
        compose.write_text(compose.read_text().replace(IMAGE, image))
        lines = (where / "SHA256SUMS").read_text().splitlines()
        lines = [f"{sha256(compose)}  compose.yaml" if ln.endswith(" compose.yaml") else ln for ln in lines]
        (where / "SHA256SUMS").write_text("\n".join(lines) + "\n")

    def set_installed_image(self, image: str) -> None:
        compose = self.dir / "compose.yaml"
        text = compose.read_text()
        start = text.index("image: ") + len("image: ")
        end = text.index(" ", start)
        compose.write_text(text[:start] + image + text[end:])

    def raw_calls(self) -> list[str]:
        path = self.state / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def calls(self) -> list[str]:
        """The calls, each `docker compose` one without the flags that pin it to this install
        (-p, --project-directory, -f, --env-file: test_every_compose_call_is_pinned checks them)."""
        return [COMPOSE_PIN.sub("docker compose ", c) for c in self.raw_calls()]

    def calls_of(self, prefix: str) -> list[str]:
        return [c for c in self.calls() if c.startswith(prefix)]

    def dotenv(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in (self.dir / ".env").read_text().splitlines():
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                out[key] = value
        return out

    def starts(self) -> int:
        path = self.state / "starts"
        return int(path.read_text()) if path.exists() else 0


class InstallerCases:
    """The cases; mixed into one TestCase class per shell below."""

    shell = "/bin/sh"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="accession-install-test.")
        self.sb = Sandbox(self.shell, Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def ok(self, result: subprocess.CompletedProcess[str]) -> str:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def fails(self, result: subprocess.CompletedProcess[str]) -> str:
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stderr

    # ---------------------------------------------------------------- clean install

    def test_clean_install(self) -> None:
        out = self.ok(self.sb.run("--yes"))
        t = self
        env = self.sb.dotenv()
        t.assertEqual(env["PUID"], "1000")
        t.assertEqual(env["PGID"], "1000")
        t.assertEqual(env["ACCESSION_BIND"], "0.0.0.0")
        t.assertEqual(env["ACCESSION_HTTP_PORT"], "8080")
        t.assertEqual(env["ACCESSION_HTTPS_PORT"], "8443")
        t.assertEqual(env["HTTPS_HOSTS"], "192.168.1.20,garage-agent")
        t.assertEqual(env["COMPOSE_PROJECT_NAME"], "accession")
        for forbidden in ("TZ", "ALLOWED_HOSTS", "BASE_URL", "TRUSTED_PROXIES"):
            t.assertNotIn(forbidden, env)
        t.assertEqual(stat.S_IMODE((self.sb.dir / ".env").stat().st_mode), 0o600)
        t.assertEqual(stat.S_IMODE((self.sb.dir / "data").stat().st_mode), 0o700)
        t.assertTrue((self.sb.dir / "backups").is_dir())
        t.assertEqual((self.sb.dir / "compose.yaml").read_text(), (ROOT / "compose.yaml").read_text())
        helper = self.sb.dir / "accession"
        t.assertTrue(os.access(helper, os.X_OK))
        t.assertEqual(helper.read_text(), INSTALL_SH.read_text())
        t.assertFalse((self.sb.dir / "compose.override.yaml").exists())
        t.assertIn(f"docker pull -q {IMAGE}", self.sb.calls())
        t.assertEqual(self.sb.starts(), 1)
        t.assertIn("http://192.168.1.20:8080/setup#code=ABCD-EFGH-0001", out)
        t.assertIn("QR[--color never http://192.168.1.20:8080/setup#code=ABCD-EFGH-0001]", out)
        t.assertIn("On this computer:    http://localhost:8080", out)
        t.assertIn("./accession status".replace("./", "~/accession/"), out)
        t.assertNotIn("Secure (built in)", out)  # no https listener answered
        t.assertFalse([c for c in self.sb.calls() if c.startswith(("tailscale serve --bg", "sudo"))])
        # Short: the real QR adds about 17 lines to the one stub line.
        t.assertLessEqual(len(out.splitlines()) + 17, 42, out)

    def test_https_address_is_printed_only_when_the_listener_answers(self) -> None:
        self.sb.set("https_ok")
        out = self.ok(self.sb.run("--yes"))
        self.assertIn("Secure (built in):   https://192.168.1.20:8443", out)
        self.assertIn("warns once", out)

    def test_https_hosts_takes_only_names_the_certificate_can_hold(self) -> None:
        # The app leaves a bad HTTPS_HOSTS entry out of its certificate (ADR-0014); the
        # installer does not write one in the first place.
        for hostname, expected in (
            ("nas.home.lan", "192.168.1.20,nas,nas.home.lan"),
            ("my_box.lan", "192.168.1.20"),
            ("box-.lan", "192.168.1.20"),
        ):
            with self.subTest(hostname=hostname):
                shutil.rmtree(self.sb.dir, ignore_errors=True)
                (self.sb.state / "containers").unlink(missing_ok=True)  # the last round's install is gone
                self.sb.set("hostname", hostname + "\n")
                self.ok(self.sb.run("--yes"))
                self.assertEqual(self.sb.dotenv()["HTTPS_HOSTS"], expected)

    def test_no_qr_command_in_the_image_just_prints_the_link(self) -> None:
        self.sb.set("no_qr")
        out = self.ok(self.sb.run("--yes"))
        self.assertIn("setup#code=ABCD-EFGH-0001", out)
        self.assertNotIn("QR[", out)
        self.assertNotIn("invalid choice", out)

    def test_non_interactive_pipe_downloads_the_helper_from_the_release(self) -> None:
        self.sb.set("ts_mode", "running")
        out = self.ok(self.sb.run(pipe=True))  # no tty, no --yes: defaults, no prompt
        t = self
        t.assertNotIn("[Y/n]", out)
        t.assertEqual((self.sb.dir / "accession").read_text(), INSTALL_SH.read_text())
        t.assertTrue(any("releases/download/v1.0.0-rc.1/install.sh" in c for c in self.sb.calls()))
        # Without a terminal nothing on the tailnet changes.
        t.assertFalse(any(c.startswith("tailscale serve --bg") for c in self.sb.calls()))

    def test_specific_version_uses_that_release(self) -> None:
        self.ok(self.sb.run("--yes", "--version", "1.0.0-rc.1"))
        self.assertTrue(
            any("releases/download/v1.0.0-rc.1/SHA256SUMS" in c for c in self.sb.calls())
        )

    def test_wget_works_when_curl_is_missing(self) -> None:
        self.sb.remove_tool("curl")
        out = self.ok(self.sb.run("--yes"))
        self.assertIn("setup#code=ABCD-EFGH-0001", out)
        self.assertTrue(self.sb.calls_of("wget"))

    def test_a_downloaded_compose_file_with_a_bad_checksum_is_refused(self) -> None:
        (self.sb.release / "compose.yaml").write_text("services: {}\n")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("compose.yaml does not match its checksum", err)
        self.assertFalse((self.sb.dir / "compose.yaml").exists())
        self.assertEqual(self.sb.starts(), 0)

    # ------------------------------------------------------------------------ ports

    def test_port_8080_busy_picks_the_next_free_port(self) -> None:
        self.sb.set("listen_ports", "8080 8443 8444")
        out = self.ok(self.sb.run("--yes"))
        env = self.sb.dotenv()
        self.assertEqual(env["ACCESSION_HTTP_PORT"], "8081")
        self.assertEqual(env["ACCESSION_HTTPS_PORT"], "8445")
        self.assertIn("http://192.168.1.20:8081/setup#code=", out)

    def test_a_bind_failure_at_start_moves_to_the_next_port(self) -> None:
        self.sb.set("busy_ports", "8080")  # not visible to ss, only to Docker at start
        out = self.ok(self.sb.run("--yes"))
        self.assertEqual(self.sb.dotenv()["ACCESSION_HTTP_PORT"], "8081")
        self.assertIn("Port 8080 was taken; using 8081", out)

    def test_an_explicit_port_that_is_busy_fails_with_the_fix(self) -> None:
        self.sb.set("busy_ports", "9000")
        err = self.fails(self.sb.run("--yes", "--port", "9000"))
        self.assertIn("port 9000 is already in use", err)
        self.assertIn("--port 9010", err)

    def test_port_flags(self) -> None:
        self.ok(self.sb.run("--yes", "--port", "8090", "--https-port", "8453"))
        env = self.sb.dotenv()
        self.assertEqual((env["ACCESSION_HTTP_PORT"], env["ACCESSION_HTTPS_PORT"]), ("8090", "8453"))
        self.assertIn("must be a number", self.fails(self.sb.run("--yes", "--port", "http")))

    def test_local_only(self) -> None:
        out = self.ok(self.sb.run("--yes", "--local-only"))
        env = self.sb.dotenv()
        t = self
        t.assertEqual(env["ACCESSION_BIND"], "127.0.0.1")
        t.assertEqual(env["HTTPS_HOSTS"], "")
        t.assertIn("On your network:     (off", out)
        t.assertIn("http://localhost:8080/setup#code=ABCD-EFGH-0001", out)
        t.assertNotIn("QR[", out)  # a phone cannot reach localhost

    # --------------------------------------------------------------------- preflight

    def test_daemon_permission_denied(self) -> None:
        self.sb.set("docker_mode", "noperm")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("not allowed to use Docker", err)
        self.assertIn('sudo usermod -aG docker "$USER"', err)
        self.assertFalse(self.sb.dir.exists())
        self.assertEqual(self.sb.calls_of("sudo"), [])

    def test_daemon_not_running(self) -> None:
        self.sb.set("docker_mode", "down")
        self.assertIn("sudo systemctl enable --now docker", self.fails(self.sb.run("--yes")))

    def test_no_docker(self) -> None:
        self.sb.remove_tool("docker")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("Docker is not installed", err)
        self.assertIn("curl -fsSL https://get.docker.com | sh", err)

    def test_no_docker_on_macos(self) -> None:
        self.sb.remove_tool("docker")
        self.sb.set("os", "Darwin")
        self.assertIn("brew install --cask docker", self.fails(self.sb.run("--yes")))

    def test_compose_too_old_or_missing(self) -> None:
        self.sb.set("compose_version", "2.20.2")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("2.20.2 is too old; Accession needs 2.24", err)
        self.sb.set("compose_version", "missing")
        self.assertIn("plugin (docker compose) is missing", self.fails(self.sb.run("--yes")))
        self.sb.set("compose_version", "v5.8.1")
        self.ok(self.sb.run("--yes"))

    def test_started_with_sudo_is_refused(self) -> None:
        self.sb.set("uid", "0")
        env_runner = self.sb.env
        self.sb.env = lambda tty: {**env_runner(tty), "SUDO_USER": "tester"}  # type: ignore[method-assign]
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("started with sudo", err)
        self.assertFalse(self.sb.dir.exists())

    def test_a_failed_image_download_leaves_the_install_as_it_was(self) -> None:
        self.ok(self.sb.run("--yes"))
        before = (self.sb.dir / "compose.yaml").read_text()
        (self.sb.release / "compose.yaml").write_text(before.replace(VERSION, "1.0.1"))
        sums = (self.sb.release / "SHA256SUMS").read_text().splitlines()
        new_sum = sha256(self.sb.release / "compose.yaml")
        sums = [f"{new_sum}  compose.yaml" if ln.endswith(" compose.yaml") else ln for ln in sums]
        (self.sb.release / "SHA256SUMS").write_text("\n".join(sums) + "\n")
        self.sb.set("pull_fails")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("could not download the image", err)
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), before)
        self.assertEqual(self.sb.starts(), 1)

    def test_unsupported_arch_and_os(self) -> None:
        self.sb.set("arch", "armv7l")
        self.assertIn("amd64 and arm64 only", self.fails(self.sb.run("--yes")))
        self.sb.set("arch", "x86_64")
        self.sb.set("os", "FreeBSD")
        self.assertIn("supports Linux and macOS", self.fails(self.sb.run("--yes")))

    # ------------------------------------------------------------------------ bundle

    def test_bundle_mode_next_to_the_script(self) -> None:
        bundle = self.sb.make_bundle()
        (self.sb.release / "SHA256SUMS").unlink()  # the network must not be used
        out = self.ok(self.sb.run("--yes", script=bundle / "install.sh"))
        t = self
        t.assertIn(f"docker load -i {bundle}/image.tar.gz", self.sb.calls())
        t.assertFalse(any("github.com" in c for c in self.sb.calls()))
        t.assertFalse(any(c.startswith("docker pull") for c in self.sb.calls()))
        t.assertIn("checksums verified", out)
        t.assertIn("setup#code=ABCD-EFGH-0001", out)

    def test_bundle_with_a_bad_checksum_is_refused(self) -> None:
        bundle = self.sb.make_bundle()
        (bundle / "image.tar.gz").write_bytes(b"tampered")
        err = self.fails(self.sb.run("--yes", "--bundle", str(bundle)))
        self.assertIn("image.tar.gz does not match its checksum", err)
        self.assertIn("Copy the bundle again", err)
        self.assertFalse(any(c.startswith("docker load") for c in self.sb.calls()))
        self.assertFalse((self.sb.dir / "compose.yaml").exists())

    def test_bundle_naming_a_path_outside_it_is_refused(self) -> None:
        bundle = self.sb.make_bundle()
        with (bundle / "SHA256SUMS").open("a") as f:
            f.write(f"{'0' * 64}  ../evil\n")
        self.assertIn("outside it", self.fails(self.sb.run("--yes", "--bundle", str(bundle))))

    # --------------------------------------------------------------------- tailscale

    def test_tailscale_offered_and_accepted(self) -> None:
        self.sb.set("ts_mode", "running")
        out = self.ok(self.sb.run(tty="y\nn\n"))
        t = self
        t.assertIn("tailscale serve --bg --https=443 http://127.0.0.1:8080", self.sb.calls())
        env = self.sb.dotenv()
        t.assertNotIn("TRUSTED_PROXIES", env)  # never written by the installer
        t.assertEqual(self.record()["tailscale"], ["on"])
        t.assertEqual(self.sb.starts(), 1, "no restart: nothing the app reads changed")
        t.assertIn("Secure (Tailscale):  https://garage-agent.tail1234.ts.net", out)
        # The code on the best phone address.
        t.assertIn("https://garage-agent.tail1234.ts.net/setup#code=ABCD-EFGH-0001", out)
        # The app answers to the tailnet name once it is claimed only if it is allowed.
        t.assertIn("docker compose exec -T accession accession-admin hosts add garage-agent.tail1234.ts.net", self.sb.calls())

    def test_rerun_with_an_existing_route_registers_the_tailnet_name_again(self) -> None:
        # An instance claimed at its LAN address before the route existed: the update run (and
        # `accession https`) register the name, idempotently.
        self.sb.set("ts_mode", "running")
        self.ok(self.sb.run("--yes", "--tailscale"))
        self.sb.set("claimed")
        before = self.sb.calls().count("docker compose exec -T accession accession-admin hosts add garage-agent.tail1234.ts.net")
        self.ok(self.sb.run("--yes"))
        self.assertEqual(self.sb.calls().count("docker compose exec -T accession accession-admin hosts add garage-agent.tail1234.ts.net"), before + 1)
        self.ok(self.sb.helper("https"))
        self.assertEqual(self.sb.calls().count("docker compose exec -T accession accession-admin hosts add garage-agent.tail1234.ts.net"), before + 2)

    def test_tailscale_declined_is_remembered(self) -> None:
        self.sb.set("ts_mode", "running")
        self.ok(self.sb.run(tty="n\n"))
        self.assertEqual(self.record()["tailscale"], ["off"])
        self.ok(self.sb.run(tty="y\n"))  # rerun: not asked again
        self.assertFalse(any(c.startswith("tailscale serve --bg") for c in self.sb.calls()))

    def test_tailscale_443_taken_uses_another_port(self) -> None:
        self.sb.set("ts_mode", "running")
        self.sb.set(
            "ts_serve",
            "https://garage-agent.tail1234.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:3000\n\n",
        )
        out = self.ok(self.sb.run("--yes", "--tailscale"))
        self.assertIn("tailscale serve --bg --https=10000 http://127.0.0.1:8080", self.sb.calls())
        self.assertIn("https://garage-agent.tail1234.ts.net:10000/setup#code=", out)

    def test_tailscale_needs_root_without_sudo_prints_the_command(self) -> None:
        self.sb.set("ts_mode", "needs_root")
        out = self.ok(self.sb.run("--yes", "--tailscale"))
        t = self
        t.assertIn("sudo tailscale serve --bg --https=443 http://127.0.0.1:8080", out)
        t.assertIn("then: ~/accession/accession setup-link", out)
        t.assertIn("sudo -n tailscale serve --bg --https=443 http://127.0.0.1:8080", self.sb.calls())
        t.assertNotIn("TRUSTED_PROXIES", self.sb.dotenv())
        t.assertIn("http://192.168.1.20:8080/setup#code=", out)
        # The person runs the sudo line: setup-link then finds the route and gives the https link.
        self.sb.set("ts_serve", "https://garage-agent.tail1234.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:8080\n\n")
        link = self.ok(self.sb.helper("setup-link"))
        t.assertIn("https://garage-agent.tail1234.ts.net/setup#code=", link)
        t.assertIn("accession add garage-agent.tail1234.ts.net", (self.sb.state / "hosts").read_text())

    def test_tailscale_needs_root_with_passwordless_sudo(self) -> None:
        self.sb.set("ts_mode", "needs_root")
        self.sb.set("sudo_ok")
        out = self.ok(self.sb.run("--yes", "--tailscale"))
        self.assertNotIn("TRUSTED_PROXIES", self.sb.dotenv())
        self.assertIn("https://garage-agent.tail1234.ts.net/setup#code=", out)

    def test_a_tailscale_serve_that_hangs_is_given_up_on(self) -> None:
        self.sb.set("ts_mode", "running")
        self.sb.set("ts_hang")
        (self.sb.bin / "sleep").unlink()
        (self.sb.bin / "sleep").symlink_to(shutil.which("sleep", path=REAL_PATH))
        out = self.ok(self.sb.run("--yes", "--tailscale", extra_env={"ACCESSION_SLOW_TIMEOUT": "2"}))
        self.assertIn("(tailscale serve, up to 2s)", out)
        self.assertIn("Tailscale did not publish Accession", out)
        self.assertIn("http://192.168.1.20:8080/setup#code=", out)

    def test_tailscale_absent(self) -> None:
        self.sb.remove_tool("tailscale")
        self.ok(self.sb.run(tty="\n"))
        self.assertEqual(self.sb.calls_of("tailscale"), [])
        err = self.sb.run("--yes", "--tailscale").stderr
        self.assertIn("Tailscale is not installed", err)

    def test_tailscale_logged_out_is_not_offered(self) -> None:
        self.sb.set("ts_mode", "stopped")
        out = self.ok(self.sb.run(tty="y\n"))
        self.assertNotIn("tailnet", out)
        self.assertFalse(any(c.startswith("tailscale serve --bg") for c in self.sb.calls()))

    def test_tailscale_on_a_loopback_only_install(self) -> None:
        self.sb.set("ts_mode", "running")
        out = self.ok(self.sb.run("--yes", "--local-only", "--tailscale"))
        self.assertNotIn("TRUSTED_PROXIES", self.sb.dotenv())
        self.assertIn("QR[--color never https://garage-agent.tail1234.ts.net/setup#code=", out)

    def test_https_off_removes_the_route(self) -> None:
        self.sb.set("ts_mode", "running")
        self.ok(self.sb.run("--yes", "--tailscale"))
        self.ok(self.sb.helper("https", "off"))
        env = self.sb.dotenv()
        self.assertNotIn("tailscale_url", self.record())
        self.assertEqual(self.record()["tailscale"], ["off"])
        self.assertIn("tailscale serve --https=443 off", self.sb.calls())
        self.assertIn("docker compose exec -T accession accession-admin hosts remove garage-agent.tail1234.ts.net", self.sb.calls())
        out = self.ok(self.sb.helper("https"))
        self.assertIn("on your tailnet at https://garage-agent.tail1234.ts.net", out)
        self.assertNotIn("TRUSTED_PROXIES", self.sb.dotenv())

    # ------------------------------------------------------------- rerun and status

    def test_rerun_is_an_update_and_never_touches_data(self) -> None:
        self.sb.set("listen_ports", "8080")
        self.ok(self.sb.run("--yes"))
        (self.sb.dir / "data" / "catalog.sqlite3").write_text("precious")
        env_before = self.sb.dotenv()
        self.sb.set("listen_ports", "8081 8443")  # our own container now holds the ports
        out = self.ok(self.sb.run("--yes"))
        t = self
        t.assertIn("Updating the install", out)
        t.assertIn(f"Already on {VERSION}", out)
        t.assertEqual(self.sb.dotenv(), env_before)
        t.assertEqual((self.sb.dir / "data" / "catalog.sqlite3").read_text(), "precious")
        t.assertEqual(self.sb.starts(), 2)
        t.assertIn("setup#code=ABCD-EFGH-0002", out)

    def test_helper_usage_and_missing_install(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.assertIn("Usage: ~/accession/accession COMMAND", self.ok(self.sb.helper("--help")))
        self.assertIn("Usage: ~/accession/accession COMMAND", self.ok(self.sb.helper()))
        self.assertIn("--local-only", self.ok(self.sb.run("--help")))
        err = self.fails(self.sb.run("status", "--yes"))  # wrong place for a flag
        self.assertTrue(err)
        shutil.rmtree(self.sb.dir)
        # The installer file runs no helper command (round 8), install or not.
        self.assertIn("the installer takes only installer options", self.fails(self.sb.run("status")))

    def test_helper_update_and_bundle_update(self) -> None:
        self.ok(self.sb.run("--yes"))
        out = self.ok(self.sb.helper("update"))
        self.assertIn(f"Already on {VERSION}", out)
        bundle = self.sb.make_bundle()
        self.ok(self.sb.helper("update", "--bundle", str(bundle)))
        self.assertIn(f"docker load -i {bundle}/image.tar.gz", self.sb.calls())

    def test_already_claimed(self) -> None:
        self.sb.set("claimed")
        out = self.ok(self.sb.run("--yes"))
        self.assertNotIn("setup#code", out)
        self.assertIn("On your network:     http://192.168.1.20:8080", out)
        link = self.ok(self.sb.helper("setup-link"))
        self.assertIn("already set up", link)

    def test_helper_status_setup_link_backup_logs(self) -> None:
        self.sb.set("uid", str(os.getuid()))  # so doctor finds data/ owned by PUID:PGID
        self.sb.set("gid", str(os.getgid()))
        self.ok(self.sb.run("--yes"))
        t = self
        status = self.ok(self.sb.helper("status"))
        t.assertIn(f"Accession {VERSION} in ~/accession", status)
        t.assertIn("Container:           running (healthy)", status)
        t.assertIn("Ready:               yes", status)
        t.assertIn("Setup:               waiting for you", status)
        link = self.ok(self.sb.helper("setup-link"))
        t.assertIn("http://192.168.1.20:8080/setup#code=ABCD-EFGH-0001", link)
        backup = self.ok(self.sb.helper("backup"))
        t.assertIn("Backup saved: ~/accession/backups/accession-backup-20260101T000000Z-0000abc1.zip", backup)
        self.ok(self.sb.helper("logs"))
        t.assertTrue([c for c in self.sb.calls() if re.fullmatch(r"docker logs --tail 100 cid\d+", c)])
        self.ok(self.sb.helper("stop"))
        t.assertNotEqual(self.sb.helper("status").returncode, 0)
        self.ok(self.sb.helper("start"))
        self.ok(self.sb.helper("restart"))
        t.assertTrue([c for c in self.sb.calls() if re.fullmatch(r"docker restart cid\d+", c)])
        doctor = self.ok(self.sb.helper("doctor"))
        t.assertIn("ok    data_dir", doctor)
        t.assertIn("Manage the Accession install", self.ok(self.sb.helper("help")))

    def test_readiness_timeout_shows_the_log_and_the_next_command(self) -> None:
        self.sb.set("never_ready")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("did not become ready within 5 seconds", err)
        # The install is taken away again, its helper with it: no hint names the helper.
        self.assertNotIn("~/accession/accession", err)
        self.assertIn("Run this again once that is fixed.", err)

    def test_custom_dir_and_symlink_offer(self) -> None:
        (self.sb.home / ".local" / "bin").mkdir(parents=True)
        target = self.sb.tmp / "elsewhere" / "acc"
        env_path = f"{self.sb.bin}:{self.sb.home}/.local/bin"
        result = subprocess.run(
            [self.shell, str(INSTALL_SH), "--dir", str(target), "--no-tailscale"],
            capture_output=True,
            text=True,
            env={**self.sb.env("y\n"), "PATH": env_path},
            stdin=subprocess.DEVNULL,
        )
        self.ok(result)
        link = self.sb.home / ".local" / "bin" / "accession"
        self.assertEqual(os.readlink(link), str(target / "accession"))

    # ------------------------------------------------------------------------- macOS

    def test_macos_uses_a_named_volume(self) -> None:
        self.sb.set("os", "Darwin")
        self.sb.set("arch", "arm64")
        self.sb.set("docker_os", "Docker Desktop")
        out = self.ok(self.sb.run("--yes"))
        override = (self.sb.dir / "compose.override.yaml").read_text()
        t = self
        t.assertIn("accession-data:/data", override)
        t.assertIn("Written by the Accession installer", override)
        t.assertTrue(any(c.startswith("docker run --rm --user 0") and "accession_accession-data:/data" in c for c in self.sb.calls()))
        t.assertIn("http://192.168.1.30:8080/setup#code=", out)
        # A second run keeps the file and its own edits.
        (self.sb.dir / "compose.override.yaml").write_text(override + "# mine\n")
        self.ok(self.sb.run("--yes"))
        t.assertIn("# mine", (self.sb.dir / "compose.override.yaml").read_text())

    def test_macos_tailscale(self) -> None:
        self.sb.set("os", "Darwin")
        self.sb.set("ts_mode", "running")
        result = self.sb.run("--yes", "--tailscale")
        self.ok(result)
        self.assertNotIn("TRUSTED_PROXIES", self.sb.dotenv())
        self.assertIn("Secure (Tailscale):  https://garage-agent.tail1234.ts.net", result.stdout)

    # --------------------------------------------------------------------- uninstall

    def test_uninstall_confirmations(self) -> None:
        self.ok(self.sb.run("--yes"))
        t = self
        t.assertIn("needs a terminal", self.fails(self.sb.helper("uninstall")))
        t.assertIn("did not match", self.fails(self.sb.helper("uninstall", tty="nope\n")))
        t.assertFalse(any("compose down" in c for c in self.sb.calls()))
        out = self.ok(self.sb.helper("uninstall", tty="uninstall\n"))
        t.assertTrue([c for c in self.sb.calls() if c.startswith("docker rm -f cid")])
        t.assertIn("Your data stays", out)
        t.assertTrue((self.sb.dir / "data").is_dir())

    def test_uninstall_delete_data_needs_the_directory_typed(self) -> None:
        self.ok(self.sb.run("--yes"))
        t = self
        err = self.fails(self.sb.helper("uninstall", "--delete-data", "--yes", tty="uninstall\nyes\n"))
        t.assertIn("the path did not match", err)
        t.assertTrue((self.sb.dir / "data").is_dir())
        t.assertFalse(any("compose down" in c for c in self.sb.calls()))
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        t.assertIn("Deleted", out)
        t.assertFalse(self.sb.dir.exists())

    def test_uninstall_removes_the_tailscale_route(self) -> None:
        self.sb.set("ts_mode", "running")
        self.ok(self.sb.run("--yes", "--tailscale"))
        self.ok(self.sb.helper("uninstall", "--yes"))
        self.assertIn("tailscale serve --https=443 off", self.sb.calls())
        self.assertIn("docker compose exec -T accession accession-admin hosts remove garage-agent.tail1234.ts.net", self.sb.calls())

    # ------------------------------------------------------------------------- agents

    def installed(self, *, claimed: bool = True) -> None:
        self.ok(self.sb.run("--yes"))
        if claimed:
            self.sb.set("claimed")
        self.sb.set("sudo_ok")

    def secret_safe(self, *results: subprocess.CompletedProcess[str]) -> None:
        """No issued secret in any recorded argv, any output, or the helper's records."""
        secrets = self.sb.secrets()
        calls = (self.sb.state / "calls").read_text() if (self.sb.state / "calls").exists() else ""
        records = "".join(p.read_text() for p in (self.sb.dir / "agents").glob("*.agent")) if (self.sb.dir / "agents").is_dir() else ""
        for secret in secrets:
            self.assertNotIn(secret, calls)
            self.assertNotIn(secret[-16:], calls)
            self.assertNotIn(secret, records)
            for r in results:
                self.assertNotIn(secret, r.stdout + r.stderr)
                self.assertNotIn(secret[-16:], r.stdout + r.stderr)

    def mode(self, path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    def test_agent_add_for_an_account_on_this_computer_with_hermes(self) -> None:
        self.installed()
        self.sb.add_stub("uv")
        home = self.sb.agent_home()
        (home / ".hermes").mkdir(parents=True)
        (home / ".hermes" / ".env").write_text("TELEGRAM_BOT_TOKEN=keep-me\nACCESSION_TOKEN=old\n")
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes")
        out = self.ok(result)
        t = self
        (secret,) = self.sb.secrets()
        token_file = home / ".config" / "accession" / "token"
        t.assertEqual(token_file.read_text(), secret + "\n")
        t.assertEqual(self.mode(token_file), 0o600)
        t.assertEqual(self.mode(token_file.parent), 0o700)
        env = (home / ".config" / "accession" / "env").read_text()
        t.assertIn("ACCESSION_URL=http://127.0.0.1:8080\n", env)
        t.assertNotIn(secret, env)
        hermes_env = (home / ".hermes" / ".env").read_text().splitlines()
        t.assertEqual(hermes_env, ["TELEGRAM_BOT_TOKEN=keep-me", f"ACCESSION_TOKEN={secret}"])
        t.assertEqual(self.mode(home / ".hermes" / ".env"), 0o600)
        t.assertEqual((home / ".hermes" / "skills" / "accession" / "SKILL.md").read_text(), "# Accession skill\n")
        t.assertTrue((home / ".local" / "bin" / "accessionctl").exists())
        t.assertTrue(any(c.startswith("uv tool install --force --offline --python 3.12 --no-index --find-links") for c in self.sb.calls()))
        # The server side: propose access, MCP switched on.
        t.assertIn("|ACTIVE|catalog:read,proposals:write|", (self.sb.state / "tokens").read_text())
        t.assertEqual((self.sb.state / "mcp").read_text().strip(), "on")
        t.assertIn("MCP was off: turned it on", out)
        t.assertIn("Checked: hermes reached http://127.0.0.1:8080 as agent:malcador (REST and MCP answer, via accessionctl)", out)
        t.assertTrue(any(c.startswith("accessionctl auth check --token-file") for c in self.sb.calls()))
        # What is left: the Hermes block with the loopback URL, and a Hermes restart.
        t.assertIn(f"merge this block into {home}/.hermes/config.yaml", out)
        t.assertIn('url: "http://127.0.0.1:8080/mcp"', out)
        t.assertIn("restart Hermes", out)
        t.assertNotIn("config.yaml", [p.name for p in (home / ".hermes").iterdir()])  # never edited
        record = (self.sb.dir / "agents" / "malcador.agent").read_text()
        t.assertIn("ACCOUNT=hermes\n", record)
        t.assertIn("CLI=uv ", record)
        t.assertEqual(self.mode(self.sb.dir / "agents"), 0o700)
        t.assertLessEqual(len(out.splitlines()), 30, out)
        self.secret_safe(result)

    def test_agent_add_refuses_before_setup(self) -> None:
        self.installed(claimed=False)
        err = self.fails(self.sb.helper("agent", "add", "malcador", "--user", "hermes"))
        self.assertIn("not set up yet: finish setup first", err)
        self.assertIn("To fix it, run:  ~/accession/accession setup-link", err)
        self.assertEqual(self.sb.secrets(), [])
        self.assertEqual(self.sb.calls_of("sudo"), [])

    def test_agent_add_refuses_an_account_that_is_not_isolated(self) -> None:
        self.installed()
        for name in ("groups_hermes", "docker_access_hermes", "readable_hermes", "nopasswd_hermes"):
            self.sb.set(name, "hermes docker" if name.startswith("groups") else "")
        self.sb.set("uid_hermes", "1000")  # the container's UID (PUID)
        first = self.sb.helper("agent", "add", "malcador", "--user", "hermes")
        err = self.fails(first)
        t = self
        for line in (
            "FAIL  hermes is in the docker group",
            "fix: sudo gpasswd -d hermes docker",
            "FAIL  hermes can use Docker",
            "FAIL  hermes can read ~/accession/data",
            "FAIL  hermes can read ~/accession/.env",
            "FAIL  hermes can use sudo without a password",
            "FAIL  hermes has UID 1000, the UID the container runs as",
        ):
            t.assertIn(line, first.stdout)
        t.assertIn("hermes is not isolated from Accession (6 check(s) failed, above), so nothing was created", err)
        t.assertIn("To fix it, run:  sudo gpasswd -d hermes docker", err)
        t.assertIn("--skip-isolation-check", err)
        t.assertEqual(self.sb.secrets(), [])
        # One failure only: exactly that check is named.
        for name in ("groups_hermes", "docker_access_hermes", "nopasswd_hermes", "uid_hermes"):
            (self.sb.state / name).unlink()
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes")
        t.assertIn("(2 check(s) failed", self.fails(result))
        t.assertIn("ok    not in the docker group", result.stdout)
        t.assertIn("To fix it, run:  chmod 700 ", result.stderr)
        # Accepting the risk goes on, with a warning.
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes", "--skip-isolation-check")
        self.ok(result)
        t.assertIn("going on because of --skip-isolation-check", result.stderr)
        self.secret_safe(result)

    def test_agent_add_without_user_writes_a_private_env_file(self) -> None:
        self.installed()
        result = self.sb.helper("agent", "add", "malcador", "--access", "read")
        out = self.ok(result)
        t = self
        (secret,) = self.sb.secrets()
        env_file = self.sb.dir / "agents" / "malcador.env"
        lines = env_file.read_text().splitlines()
        t.assertIn("ACCESSION_URL=http://192.168.1.20:8080", lines)
        t.assertIn(f"ACCESSION_TOKEN={secret}", lines)
        t.assertEqual(self.mode(env_file), 0o600)
        t.assertEqual(self.mode(env_file.parent), 0o700)
        t.assertEqual(self.sb.calls_of("sudo"), [])
        t.assertIn("|ACTIVE|catalog:read|", (self.sb.state / "tokens").read_text())
        t.assertIn("Token stored in ~/accession/agents/malcador.env (mode 0600)", out)
        # The LAN address does not answer from the stub's loopback-only server: checked locally.
        t.assertIn("(checked at http://127.0.0.1:8080: http://192.168.1.20:8080 did not answer from this computer)", out)
        t.assertIn("via curl", out)
        t.assertTrue(any(c.startswith("curl -s -o /dev/null -w %{http_code} --max-time 10 -K - ") for c in self.sb.calls()))
        t.assertIn('url: "http://192.168.1.20:8080/mcp"', out)
        self.secret_safe(result)

    def test_agent_add_url_flag_and_validation(self) -> None:
        self.installed()
        out = self.ok(self.sb.helper("agent", "add", "bot", "--url", "http://127.0.0.1:8080/"))
        self.assertIn("ACCESSION_URL=http://127.0.0.1:8080\n", (self.sb.dir / "agents" / "bot.env").read_text())
        self.assertIn("Checked: the token in ~/accession/agents/bot.env reached http://127.0.0.1:8080", out)
        t = self
        t.assertIn("--access must be read, propose or write", self.fails(self.sb.helper("agent", "add", "x", "--access", "admin")))
        t.assertIn("an agent needs a name", self.fails(self.sb.helper("agent", "add", "Bad Name")))
        t.assertIn("an agent needs a name", self.fails(self.sb.helper("agent", "add")))
        t.assertIn("--url must start with http", self.fails(self.sb.helper("agent", "add", "x", "--url", "ftp://h")))
        t.assertIn("need --user ACCOUNT", self.fails(self.sb.helper("agent", "add", "x", "--hermes")))
        t.assertIn("unknown option for agent add", self.fails(self.sb.helper("agent", "add", "x", "--bogus")))
        t.assertIn("already exists", self.fails(self.sb.helper("agent", "add", "bot")))
        t.assertIn("Connect an AI agent", self.ok(self.sb.helper("agent", "help")))
        t.assertIn("agent add NAME [--user ACCOUNT]", self.ok(self.sb.helper("help")))

    def test_agent_add_sudo_password_needs_a_terminal(self) -> None:
        self.installed()
        (self.sb.state / "sudo_ok").unlink()
        self.sb.set("sudo_password")
        err = self.fails(self.sb.helper("agent", "add", "malcador", "--user", "hermes"))
        self.assertIn("sudo needs your password, and there is no terminal to ask for it", err)
        self.assertIn("sudo -v && ~/accession/accession agent add malcador --user hermes", err)
        self.assertEqual(self.sb.secrets(), [])
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes", tty="\n")
        self.ok(result)
        self.assertIn("sudo -v", self.sb.calls())
        self.secret_safe(result)

    def test_agent_add_unknown_or_own_account(self) -> None:
        self.installed()
        self.sb.set("nouser_hermes")
        err = self.fails(self.sb.helper("agent", "add", "malcador", "--user", "hermes"))
        self.assertIn("there is no account named hermes", err)
        self.assertIn("sudo adduser --disabled-password --gecos '' hermes", err)
        err = self.fails(self.sb.helper("agent", "add", "malcador", "--user", "tester"))
        self.assertIn("tester is your own account", err)
        self.assertIn("is not an account name", self.fails(self.sb.helper("agent", "add", "m", "--user", "-x")))

    def test_agent_add_runs_as_root_is_refused(self) -> None:
        self.installed()
        self.sb.set("uid", "0")
        self.assertIn("not as root", self.fails(self.sb.helper("agent", "add", "malcador", "--user", "hermes")))

    def test_agent_add_without_uv_or_python_continues_and_checks_with_curl(self) -> None:
        self.installed()
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes", "--skills-dir", "/nonexistent-but-absolute")
        t = self
        out = result.stdout
        t.assertEqual(result.returncode, 0, out + result.stderr)
        t.assertIn("accessionctl was not installed (it needs uv, pipx or Python 3.12 for hermes); MCP over HTTP does not need it", out)
        t.assertIn("(REST and MCP answer, via curl)", out)
        t.assertFalse([c for c in self.sb.calls() if "astral.sh" in c])  # never offered without a terminal
        t.assertNotIn("merge this block into", out)  # no Hermes on this account
        t.assertIn("point the agent's MCP client at http://127.0.0.1:8080/mcp", out)
        self.secret_safe(result)

    def test_agent_add_offers_uv_on_a_terminal_and_skips_it_by_default(self) -> None:
        self.installed()
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes", tty="\n")
        self.ok(result)
        self.assertIn("Install uv for hermes now", result.stderr)
        self.assertIn("[y/N]", result.stderr)
        self.assertFalse([c for c in self.sb.calls() if "astral.sh" in c])

    def test_agent_add_falls_back_to_a_venv(self) -> None:
        self.installed()
        self.sb.add_stub("python3")
        self.sb.set("python312")
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes")
        out = self.ok(result)
        home = self.sb.agent_home()
        self.assertIn(f"accessionctl 1.0.0-rc.1 installed for hermes (venv): {home}/.local/bin/accessionctl", out)
        self.assertEqual(os.readlink(home / ".local" / "bin" / "accessionctl"), f"{home}/.local/share/accession/venv/bin/accessionctl")
        self.assertTrue(any(c.startswith("venv-python -m pip install --quiet --disable-pip-version-check --no-index --find-links") for c in self.sb.calls()))
        self.assertIn("via accessionctl", out)
        self.secret_safe(result)

    def test_agent_add_uses_pipx_when_uv_cannot(self) -> None:
        self.installed()
        self.sb.add_stub("uv")
        self.sb.set("uv_fails")  # uv finds no Python 3.12 and may not download one
        self.sb.add_stub("pipx")
        self.sb.add_stub("python3")
        self.sb.set("python312")
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes")
        out = self.ok(result)
        self.assertIn("installed for hermes (pipx)", out)
        self.assertTrue(any(c.startswith("pipx install --force --python ") and c.endswith("(PIP_NO_INDEX=1)") for c in self.sb.calls()))
        self.assertIn("CLI=pipx ", (self.sb.dir / "agents" / "malcador.agent").read_text())
        self.secret_safe(result)

    def test_agent_add_no_cli(self) -> None:
        self.installed()
        self.sb.add_stub("uv")
        out = self.ok(self.sb.helper("agent", "add", "malcador", "--user", "hermes", "--no-cli", "--hermes"))
        self.assertNotIn("accessionctl", out.split("Later:")[0])
        self.assertFalse(self.sb.calls_of("uv tool install"))
        self.assertTrue((self.sb.agent_home() / ".hermes" / "skills" / "accession" / "SKILL.md").exists())
        self.assertIn(f"{self.sb.agent_home()}/.hermes/.env", out)

    def test_agent_add_with_two_admins_needs_a_sponsor(self) -> None:
        self.installed()
        self.sb.set("two_admins")
        err = self.fails(self.sb.helper("agent", "add", "malcador"))
        self.assertIn("more than one administrator", err)
        self.assertIn("--sponsor <username>", err)
        self.ok(self.sb.helper("agent", "add", "malcador", tty="ben\n"))
        self.assertIn("|ben", (self.sb.state / "tokens").read_text())
        self.ok(self.sb.helper("agent", "add", "other", "--sponsor", "zoe"))
        self.assertIn("|zoe", (self.sb.state / "tokens").read_text())

    def test_agent_add_server_refusal_and_mcp_locked(self) -> None:
        self.installed()
        self.sb.set("create_fails")
        err = self.fails(self.sb.helper("agent", "add", "malcador", "--access", "write"))
        self.assertIn("the server did not create the agent: scopes: the sponsor does not hold catalog:write", err)
        (self.sb.state / "create_fails").unlink()
        self.sb.set("mcp", "locked")
        result = self.sb.helper("agent", "add", "malcador")
        out = self.ok(result)
        self.assertIn("MCP_ENABLED=false in ~/accession/.env keeps MCP off", result.stderr)
        self.assertIn("(REST answer, via curl)", out)

    def test_agent_add_revokes_the_token_when_it_cannot_be_stored(self) -> None:
        self.installed()
        home = self.sb.agent_home()
        home.mkdir()
        (home / ".config").write_text("not a directory")
        result = self.sb.helper("agent", "add", "malcador", "--user", "hermes")
        err = self.fails(result)
        self.assertIn("the token could not be stored for hermes", err)
        self.assertIn("it was revoked again", err)
        self.assertEqual(self.sb.token_status("malcador"), ["REVOKED"])
        self.secret_safe(result)

    def test_agent_list_check_rotate_remove(self) -> None:
        self.installed()
        self.sb.add_stub("uv")
        home = self.sb.agent_home()
        (home / ".hermes").mkdir(parents=True)
        (home / ".hermes" / ".env").write_text("OTHER=1\n")
        results = [self.sb.helper("agent", "add", "malcador", "--user", "hermes")]
        self.ok(results[-1])
        t = self
        results.append(self.sb.helper("agent", "list"))
        listing = self.ok(results[-1])
        t.assertIn("MCP (how agents connect): on", listing)
        t.assertRegex(listing, r"malcador\s+propose\s+never\s+hermes, on this computer")
        results.append(self.sb.helper("agent", "check", "malcador"))
        check = self.ok(results[-1])
        t.assertIn("ok    its token is active (propose; last used never)", check)
        t.assertIn("ok    not in the docker group", check)
        t.assertIn("ok    hermes reached http://127.0.0.1:8080", check)
        # Rotate: a new secret in both files, the old one dead.
        (old,) = self.sb.secrets()
        results.append(self.sb.helper("agent", "rotate", "malcador"))
        self.ok(results[-1])
        new = [s for s in self.sb.secrets() if s != old][0]
        t.assertEqual((home / ".config" / "accession" / "token").read_text(), new + "\n")
        t.assertIn(f"ACCESSION_TOKEN={new}", (home / ".hermes" / ".env").read_text())
        t.assertIn("Restart Hermes", results[-1].stdout)
        # Remove: typed confirmation; the account's files stay without --purge.
        t.assertIn("needs a terminal to confirm", self.fails(self.sb.helper("agent", "remove", "malcador")))
        t.assertIn("did not match", self.fails(self.sb.helper("agent", "remove", "malcador", tty="nope\n")))
        t.assertEqual(self.sb.token_status("malcador"), ["ACTIVE"])
        results.append(self.sb.helper("agent", "remove", "malcador", tty="malcador\n"))
        t.assertIn("Revoked agent:malcador", self.ok(results[-1]))
        t.assertIn("hermes's files were left alone", results[-1].stdout)
        t.assertEqual(self.sb.token_status("malcador"), ["REVOKED"])
        t.assertTrue((home / ".config" / "accession" / "token").exists())
        t.assertFalse((self.sb.dir / "agents" / "malcador.agent").exists())
        t.assertIn("there is no agent named malcador", self.fails(self.sb.helper("agent", "check", "malcador")))
        # --purge deletes the token, the skill, the CLI and the Hermes line, and keeps the rest.
        self.ok(self.sb.helper("agent", "add", "malcador", "--user", "hermes"))
        results.append(self.sb.helper("agent", "remove", "malcador", "--purge", "--yes"))
        self.ok(results[-1])
        t.assertFalse((home / ".config" / "accession" / "token").exists())
        t.assertFalse((home / ".hermes" / "skills" / "accession").exists())
        t.assertFalse((home / ".local" / "bin" / "accessionctl").exists())
        t.assertEqual((home / ".hermes" / ".env").read_text(), "OTHER=1\n")
        t.assertIn("uv tool uninstall accessionctl", self.sb.calls())
        t.assertIn("No agents yet", self.ok(self.sb.helper("agent", "list")))
        self.secret_safe(*results)

    def test_agent_access_changes_the_scopes_and_reprints_the_block(self) -> None:
        self.installed()
        home = self.sb.agent_home()
        (home / ".hermes").mkdir(parents=True)
        results = [self.sb.helper("agent", "add", "malcador", "--user", "hermes")]
        self.ok(results[-1])
        t = self
        (secret,) = self.sb.secrets()
        token_file = home / ".config" / "accession" / "token"
        before = token_file.read_text()
        sudo_calls = len(self.sb.calls_of("sudo"))
        results.append(self.sb.helper("agent", "access", "malcador", "write"))
        out = self.ok(results[-1])
        t.assertIn("|ACTIVE|catalog:read,catalog:write,proposals:write|", (self.sb.state / "tokens").read_text())
        t.assertIn("agent:malcador: propose -> write (reads and changes the catalog", out)
        t.assertIn("Its secret is unchanged.", out)
        t.assertIn("include: [catalog_search, catalog_propose_change, catalog_update_work]", out)
        t.assertIn('url: "http://127.0.0.1:8080/mcp"', out)
        t.assertIn("~hermes/.hermes/config.yaml with this block, then restart Hermes", out)
        # The same secret, untouched files, no sudo: only the server side changed.
        t.assertEqual(self.sb.secrets(), [secret])
        t.assertEqual(token_file.read_text(), before)
        t.assertEqual(len(self.sb.calls_of("sudo")), sudo_calls)
        t.assertIn("ACCESS=write\n", (self.sb.dir / "agents" / "malcador.agent").read_text())
        t.assertRegex(self.ok(self.sb.helper("agent", "list")), r"malcador\s+write\s+never")
        # The same level again changes nothing and prints no block.
        results.append(self.sb.helper("agent", "access", "malcador", "write"))
        again = self.ok(results[-1])
        t.assertIn("already has write access", again)
        t.assertNotIn("mcp_servers", again)
        # Narrowing works the same way.
        results.append(self.sb.helper("agent", "access", "malcador", "read"))
        out = self.ok(results[-1])
        t.assertIn("write -> read", out)
        t.assertIn("include: [catalog_search]\n", out)
        t.assertIn("|ACTIVE|catalog:read|", (self.sb.state / "tokens").read_text())
        self.secret_safe(*results)

    def test_agent_access_for_an_env_file_agent_and_refusals(self) -> None:
        self.installed()
        self.ok(self.sb.helper("agent", "add", "bot", "--access", "read"))
        t = self
        result = self.sb.helper("agent", "access", "bot", "propose")
        out = self.ok(result)
        t.assertIn('url: "http://192.168.1.20:8080/mcp"', out)  # the address in its env file
        t.assertIn("include: [catalog_search, catalog_propose_change]", out)
        t.assertIn("then restart the agent runtime so it loads the new list", out)
        t.assertEqual(self.sb.calls_of("sudo"), [])
        self.secret_safe(result)
        t.assertIn("must be read, propose or write", self.fails(self.sb.helper("agent", "access", "bot")))
        t.assertIn("must be read, propose or write (not admin)", self.fails(self.sb.helper("agent", "access", "bot", "admin")))
        t.assertIn("say which agent", self.fails(self.sb.helper("agent", "access")))
        t.assertIn("takes no options", self.fails(self.sb.helper("agent", "access", "bot", "read", "--yes")))
        t.assertIn("there is no agent named ghost", self.fails(self.sb.helper("agent", "access", "ghost", "read")))
        self.sb.set("scopes_fails")
        err = self.fails(self.sb.helper("agent", "access", "bot", "write"))
        t.assertIn("the server did not change the access: scopes: the sponsor does not hold catalog:write", err)
        t.assertIn("|ACTIVE|catalog:read,proposals:write|", (self.sb.state / "tokens").read_text())
        (self.sb.state / "scopes_fails").unlink()
        self.sb.set("sponsor_limits")
        result = self.sb.helper("agent", "access", "bot", "write")
        self.ok(result)
        t.assertIn("its sponsor does not hold all of these, so it may use only: catalog:read", result.stderr)
        t.assertIn("access NAME LEVEL", self.ok(self.sb.helper("agent", "help")))

    def test_agent_check_reports_a_broken_connection(self) -> None:
        self.installed()
        self.ok(self.sb.helper("agent", "add", "bot"))
        (self.sb.dir / "agents" / "bot.env").write_text("ACCESSION_URL=http://127.0.0.1:8080\nACCESSION_TOKEN=acc_wrong\n")
        result = self.sb.helper("agent", "check", "bot")
        self.fails(result)
        self.assertIn("FAIL  HTTP 401 from http://127.0.0.1:8080/api/v1/auth/me", result.stdout)
        self.assertIn("ok    MCP is on", result.stdout)


    # ------------------------------------------------- another install, names, the directory

    def other_install(
        self,
        workdir: str | None = None,
        name: str = "accession",
        project: str | None = None,
        *,
        live: bool = True,
        compose_file: str | None = "compose.yaml",
        image: str = "",
        status: str = "",
    ) -> str:
        """A container of another install made from WORKDIR (by default a live install elsewhere:
        its directory holds an Accession compose.yaml; live=False: the directory is gone)."""
        project = name if project is None else project
        if workdir is None:
            workdir = str(self.sb.tmp / "srv" / "accession")
        if workdir and live and project:
            Path(workdir).mkdir(parents=True, exist_ok=True)
            if compose_file:
                shutil.copy(ROOT / "compose.yaml", Path(workdir) / compose_file)
        with (self.sb.state / "containers").open("a") as f:
            f.write(f"{name}|{project}|{workdir}|{image}|{status}\n")
        return workdir

    def test_a_name_taken_with_an_explicit_dir_suggests_that_dir(self) -> None:
        self.other_install()
        lab = self.sb.tmp / "lab"
        err = self.fails(self.sb.run("--yes", "--dir", str(lab), "--name", "accession"))
        self.assertIn(f"--dir {lab} --name accession-2", err)
        self.assertFalse(lab.exists())

    def test_name_flag(self) -> None:
        self.ok(self.sb.run("--yes", "--name", "lab"))
        self.assertEqual(self.sb.dotenv()["COMPOSE_PROJECT_NAME"], "lab")
        self.assertIn("lab|lab|", (self.sb.state / "containers").read_text())
        self.ok(self.sb.run("--yes", "--name", "lab"))  # the same name again is fine
        err = self.fails(self.sb.run("--yes", "--name", "prod"))
        self.assertIn('this install is named "lab"', err)
        self.assertIn("a name: lowercase letters", self.fails(self.sb.run("--yes", "--name", "Bad Name", "--dir", str(self.sb.tmp / "x"))))

    def test_remove_orphans_is_never_used(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.ok(self.sb.run("--yes"))
        self.ok(self.sb.helper("uninstall", "--yes"))
        self.assertFalse([c for c in self.sb.calls() if "--remove-orphans" in c])

    def test_a_directory_holding_other_files_is_refused(self) -> None:
        (self.sb.home / "notes.txt").write_text("mine")
        err = self.fails(self.sb.run("--yes", "--dir", str(self.sb.home)))
        self.assertIn("holds other files (notes.txt)", err)
        self.assertFalse((self.sb.home / ".env").exists())

    def test_uninstall_delete_data_removes_only_what_the_install_owns(self) -> None:
        self.ok(self.sb.run("--yes"))
        (self.sb.dir / "notes.txt").write_text("mine")
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        t = self
        t.assertIn("It then DELETES what the installer made here: data/ (the catalog and photos), backups/ (every backup in it, the kept ones too), .env", out)
        t.assertEqual(sorted(p.name for p in self.sb.dir.iterdir()), ["notes.txt"])
        t.assertIn("Left ~/accession in place: it also holds notes.txt", out)

    # ------------------------------------------------------------ Docker Desktop: data

    def desktop(self) -> None:
        self.sb.set("os", "Darwin")
        self.sb.set("arch", "arm64")
        self.sb.set("docker_os", "Docker Desktop")

    def test_docker_desktop_names_the_volume_it_owns(self) -> None:
        self.desktop()
        t = self
        t.assertIn("  Your catalog:        the Docker volume accession_accession-data", self.ok(self.sb.run("--yes")))
        t.assertFalse((self.sb.dir / "data").exists(), "no misleading empty data/")
        t.assertIn("the Docker volume accession_accession-data", self.ok(self.sb.helper("doctor")))
        out = self.ok(self.sb.helper("uninstall", "--yes"))
        t.assertIn("Your data stays in the Docker volume accession_accession-data", out)
        self.ok(self.sb.run("--yes"))
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        t.assertIn("the Docker volume accession_accession-data (the catalog and photos)", out)
        t.assertIn("docker volume rm accession_accession-data", self.sb.calls())
        t.assertFalse(self.sb.dir.exists())

    # --------------------------------------------------------------- the setup code

    def test_the_setup_code_never_reaches_an_argument_list(self) -> None:
        out = self.ok(self.sb.run("--yes"))
        self.assertIn("QR[--color never http://192.168.1.20:8080/setup#code=ABCD-EFGH-0001]", out)
        self.ok(self.sb.helper("setup-link"))
        self.ok(self.sb.helper("restart"))
        self.ok(self.sb.helper("status"))
        calls = (self.sb.state / "calls").read_text()
        self.assertNotIn("ABCD-EFGH", calls)
        self.assertIn("accession-admin qr --color never -", calls)

    # ---------------------------------------------------- who the container runs as

    def adopt_dir(self, *, env: str | None = None, compose: str | None = None) -> None:
        """A pre-installer install: compose.yaml and a non-empty data/, maybe an .env."""
        self.sb.dir.mkdir()
        (self.sb.dir / "compose.yaml").write_text(compose or (ROOT / "compose.yaml").read_text())
        (self.sb.dir / "data" / "db").mkdir(parents=True)
        if env is not None:
            (self.sb.dir / ".env").write_text(env)

    def test_the_group_is_the_users_own_not_the_directorys(self) -> None:
        self.sb.fake_data_owner(1000, 0)  # macOS /tmp: group wheel
        self.ok(self.sb.run("--yes"))
        self.assertEqual(self.sb.dotenv()["PGID"], "1000")

    def test_rootless_docker_runs_as_root_inside_the_container(self) -> None:
        self.sb.set("docker_security", "[name=seccomp,profile=builtin name=rootless name=cgroupns]")
        out = self.ok(self.sb.run("--yes"))
        env = self.sb.dotenv()
        self.assertEqual((env["PUID"], env["PGID"]), ("0", "0"))
        self.assertIn("Rootless Docker: the app runs as root inside its container, which is you outside it", out)
        self.assertNotIn("FAIL", self.sb.helper("doctor").stdout.split("App checks")[0])

    # --------------------------------------------------------------- TRUSTED_PROXIES

    def test_doctor_explains_trusted_proxies_with_tailscale(self) -> None:
        self.sb.set("ts_mode", "running")
        self.ok(self.sb.run("--yes", "--tailscale"))
        doctor = self.sb.helper("doctor").stdout
        self.assertIn("TRUSTED_PROXIES is not set (optional)", doctor)

    # ------------------------------------------------------- adopting an older install

    def test_a_second_instance_registers_and_removes_the_tailnet_name_in_its_own_app(self) -> None:
        self.sb.set("ts_mode", "running")
        self.ok(self.sb.run("--yes", "--tailscale"))
        lab = self.sb.tmp / "lab" / "accession"
        self.ok(self.sb.run("--yes", "--tailscale", "--dir", str(lab), "--name", "accession-lab",
                            "--port", "18100", "--https-port", "18101"))
        hosts = (self.sb.state / "hosts").read_text().splitlines()
        self.assertEqual(hosts, ["accession add garage-agent.tail1234.ts.net",
                                 "accession-lab add garage-agent.tail1234.ts.net"])
        self.assertIn("tailscale serve --bg --https=10000 http://127.0.0.1:18100", self.sb.calls())
        # Removing the second install removes its route and its name, and nothing of the first.
        self.ok(self.sb.run("uninstall", "--yes", script=lab / "accession"))
        hosts = (self.sb.state / "hosts").read_text().splitlines()
        self.assertEqual(hosts[-1], "accession-lab remove garage-agent.tail1234.ts.net")
        self.assertNotIn("accession remove garage-agent.tail1234.ts.net", hosts)
        self.assertIn("tailscale serve --https=10000 off", self.sb.calls())
        serve = (self.sb.state / "ts_serve").read_text()
        self.assertIn("proxy http://127.0.0.1:8080", serve)
        self.assertNotIn("18100", serve)

    def test_an_install_with_its_own_tls_certificate_is_probed_over_https(self) -> None:
        self.ok(self.sb.run("--yes"))
        with (self.sb.dir / ".env").open("a") as f:
            f.write("TLS_CERT_FILE=/data/tls/cert.pem\nTLS_KEY_FILE=/data/tls/key.pem\n")
        self.sb.set("tls_main")
        out = self.ok(self.sb.helper("restart"))
        self.assertIn("On this computer:    https://localhost:8080", out)
        self.assertIn("Ready:               yes", self.ok(self.sb.helper("status")))


    # ------------------------------------------------------- update: backup, rollback

    def claimed_install_at(self, version: str) -> str:
        self.ok(self.sb.run("--yes"))
        self.sb.set("claimed")
        old = IMAGE.replace(VERSION, version)
        self.sb.set_installed_image(old)
        return (self.sb.dir / "compose.yaml").read_text()

    def test_update_backs_up_first_and_keeps_the_previous_compose_file(self) -> None:
        before = self.claimed_install_at("1.0.0-rc.0")
        starts = self.sb.starts()
        out = self.ok(self.sb.helper("update"))
        t = self
        calls = self.sb.calls()
        backup_at = calls.index("docker compose exec -T accession accession-admin backup --keep pre-update --json")
        t.assertGreater(len([c for c in calls[backup_at:] if c.startswith("docker compose up -d")]), 0)
        t.assertEqual(self.sb.starts(), starts + 1)
        t.assertIn("Backed up first: ~/accession/backups/accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip", out)
        t.assertEqual((self.sb.dir / "compose.yaml.before-1.0.0-rc.0").read_text(), before)
        t.assertIn(f"is now version {VERSION}", out)
        t.assertIn("To go back to 1.0.0-rc.0: ~/accession/accession rollback", out)

    def test_a_failed_backup_stops_the_update_before_anything_changes(self) -> None:
        before = self.claimed_install_at("1.0.0-rc.0")
        self.sb.set("backup_fails")
        err = self.fails(self.sb.helper("update"))
        self.assertIn("the backup before the update failed (backup failed: disk full), so nothing was changed", err)
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), before)

    def test_update_refuses_an_older_release_without_force(self) -> None:
        self.claimed_install_at("1.0.1")
        err = self.fails(self.sb.helper("update"))
        self.assertIn(f"{VERSION} is older than the installed 1.0.1", err)
        self.assertIn("~/accession/accession rollback", err)
        self.ok(self.sb.helper("update", "--force"))
        self.assertIn(VERSION, (self.sb.dir / "compose.yaml").read_text())

    def test_the_same_version_again_says_so_and_makes_no_backup(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.sb.set("claimed")
        out = self.ok(self.sb.helper("update"))
        self.assertIn(f"Already on {VERSION}", out)
        self.assertFalse([c for c in self.sb.calls() if "accession-admin backup" in c])
        self.assertFalse(list(self.sb.dir.glob("compose.yaml.before-*")))

    # --------------------------------------------------------------- printed fixes

    def test_printed_fixes_match_how_the_installer_was_started(self) -> None:
        self.sb.set("busy_ports", "9000")
        err = self.fails(self.sb.run("--port", "9000", pipe=True))
        self.assertIn("releases/latest/download/install.sh | sh -s -- --port 9010", err)
        err = self.fails(self.sb.run("--yes", "--port", "9000"))
        self.assertIn(f"sh {INSTALL_SH} --port 9010", err)
        self.sb.set("busy_ports", "")
        self.ok(self.sb.run("--yes"))
        self.sb.set("busy_ports", "9000")
        err = self.fails(self.sb.helper("update", "--port", "9000"))
        self.assertIn("~/accession/accession update --port 9010", err)
        self.assertNotIn("sh install.sh", err)

    # ------------------------------------------------------------ release pinning

    def test_the_latest_release_is_resolved_once(self) -> None:
        self.ok(self.sb.run("--yes"))
        calls = self.sb.calls()
        self.assertFalse([c for c in calls if "latest/download" in c])
        for name in ("SHA256SUMS", "compose.yaml", "install.sh"):
            self.assertTrue([c for c in calls if f"releases/download/v1.0.0-rc.1/{name}" in c], name)
        self.assertTrue([c for c in calls if "--proto-redir =https" in c])

    def test_wget_follows_only_https_redirects(self) -> None:
        self.sb.remove_tool("curl")
        self.ok(self.sb.run("--yes"))
        downloads = [c for c in self.sb.calls_of("wget") if "releases/download/" in c]
        self.assertTrue(downloads)
        self.assertTrue(all("--max-redirect=0" in c for c in downloads), downloads)

    def test_a_digest_pinned_compose_file(self) -> None:
        digest = "sha256:" + "ab" * 32
        self.sb.set_release_image(f"{IMAGE}@{digest}")
        out = self.ok(self.sb.run("--yes"))
        self.assertIn(f"docker pull -q {IMAGE}@{digest}", self.sb.calls())
        self.assertIn(f"Accession {VERSION} is installed and running.", out)
        self.assertIn(f"Accession {VERSION} in ~/accession", self.ok(self.sb.helper("status")))

    # ------------------------------------------------------------ the setup link

    def test_start_restart_and_status_before_setup_show_the_link(self) -> None:
        self.ok(self.sb.run("--yes"))
        out = self.ok(self.sb.helper("restart"))
        self.assertIn("setup#code=ABCD-EFGH-0002", out)
        self.assertIn("QR[", out)
        self.assertIn("setup#code=ABCD-EFGH-0002", self.ok(self.sb.helper("status")))
        self.ok(self.sb.helper("stop"))
        self.assertIn("setup#code=ABCD-EFGH-0003", self.ok(self.sb.helper("start")))
        self.sb.set("claimed")
        self.assertNotIn("setup#code", self.ok(self.sb.helper("restart")))

    # --------------------------------------------------------- agents and the helper

    def test_agent_access_keeps_scopes_it_does_not_manage(self) -> None:
        self.installed()
        self.ok(self.sb.helper("agent", "add", "bot"))
        tokens = self.sb.state / "tokens"
        tokens.write_text(tokens.read_text().replace("|catalog:read,proposals:write|", "|activity:read,catalog:read,proposals:write|"))
        out = self.ok(self.sb.helper("agent", "access", "bot", "read"))
        self.assertIn("propose -> read", out)
        scopes = tokens.read_text().split("|")[2]
        self.assertEqual(sorted(scopes.split(",")), ["activity:read", "catalog:read"])
        self.assertRegex(self.ok(self.sb.helper("agent", "list")), r"bot\s+read")

    def test_the_helper_manages_its_own_directory(self) -> None:
        self.ok(self.sb.run("--yes"))
        out = self.ok(self.sb.helper("status", extra_env={"ACCESSION_DIR": str(self.sb.tmp / "elsewhere")}))
        self.assertIn(f"Accession {VERSION} in ~/accession", out)
        err = self.fails(self.sb.helper("--dir", str(self.sb.tmp / "elsewhere"), "status"))
        self.assertIn("no Accession install found in", err)

    def test_agent_add_will_not_replace_another_instances_token_unasked(self) -> None:
        self.installed()
        cfg = self.sb.agent_home() / ".config" / "accession"
        cfg.mkdir(parents=True)
        (cfg / "env").write_text("ACCESSION_URL=http://127.0.0.1:9999\n")
        (cfg / "token").write_text("acc_other\n")
        err = self.fails(self.sb.helper("agent", "add", "malcador", "--user", "hermes"))
        self.assertIn("hermes already holds a token for another Accession (http://127.0.0.1:9999)", err)
        self.assertIn("--replace", err)
        self.assertEqual(self.sb.secrets(), [])
        self.ok(self.sb.helper("agent", "add", "malcador", "--user", "hermes", "--replace"))
        self.assertIn("ACCESSION_URL=http://127.0.0.1:8080", (cfg / "env").read_text())

    # ---------------------------------------------------------------------- smaller

    def test_other_port_conflict_messages_also_move_to_the_next_port(self) -> None:
        for fmt in ("inuse", "desktop"):
            with self.subTest(fmt=fmt):
                shutil.rmtree(self.sb.dir, ignore_errors=True)
                (self.sb.state / "containers").unlink(missing_ok=True)
                self.sb.set("busy_ports", "8080")
                self.sb.set("busy_format", fmt)
                out = self.ok(self.sb.run("--yes"))
                self.assertIn("Port 8080 was taken; using 8081", out)

    def test_the_symlink_question_defaults_to_no(self) -> None:
        (self.sb.home / ".local" / "bin").mkdir(parents=True)
        env = {"PATH": f"{self.sb.bin}:{self.sb.home}/.local/bin"}
        result = self.sb.run("--no-tailscale", tty="\n", extra_env=env)
        self.ok(result)
        self.assertIn("[y/N]", result.stderr)
        self.assertFalse((self.sb.home / ".local" / "bin" / "accession").exists())

    def test_tailscale_without_a_terminal_gets_one_summary_line(self) -> None:
        self.sb.set("ts_mode", "running")
        out = self.ok(self.sb.run(pipe=True))
        self.assertIn("Tailscale runs here: for a trusted https address, run ~/accession/accession https", out)

    def test_macos_finds_the_tailscale_app(self) -> None:
        self.sb.set("os", "Darwin")
        app = self.sb.tmp / "Tailscale"
        shutil.copy(self.sb.bin / "tailscale", app)
        self.sb.remove_tool("tailscale")
        self.ok(self.sb.run("--yes", "--local-only", "--tailscale", extra_env={"ACCESSION_TAILSCALE_APP": str(app)}))
        self.assertIn("tailscale serve --bg --https=443 http://127.0.0.1:8080", self.sb.calls())

    def test_a_vpn_exit_node_is_not_the_lan_address(self) -> None:
        self.sb.set("route_src", "100.101.102.103")
        out = self.ok(self.sb.run("--yes"))
        self.assertIn("On your network:     http://192.168.1.20:8080", out)

    def test_small_helper_texts(self) -> None:
        self.installed()
        t = self
        t.assertIn("agent add NAME [--user ACCOUNT]", self.ok(self.sb.helper("help")))
        self.ok(self.sb.helper("agent", "add", "bot"))
        err = self.fails(self.sb.helper("agent", "remove", "bot"))
        t.assertIn("~/accession/accession agent remove bot --yes", err)
        tokens = self.sb.state / "tokens"
        tokens.write_text(tokens.read_text().replace("|never|", "|2026-12-05T10:04:59Z|"))
        t.assertRegex(self.ok(self.sb.helper("agent", "list")), r"bot\s+propose\s+2026-12-05 10:04 UTC")
        out = self.ok(self.sb.helper("agent", "remove", "bot", "--yes"))
        t.assertIn("No agents are left, but MCP is still on", out)
        backup = self.ok(self.sb.helper("backup"))
        t.assertIn("Backup saved: ~/accession/backups/accession-backup-20260101T000000Z-0000abc1.zip (11 bytes)", backup)
        t.assertNotIn("/backups/accession", backup.replace("~/accession/backups/", ""))
        t.assertNotIn("schema:", backup)

    def needs_ps(self) -> None:
        if not Path("/bin/ps").exists():
            self.skipTest("the interrupt stub needs /bin/ps")

    def volumes(self) -> list[str]:
        path = self.sb.state / "volumes"
        return [ln.split("|")[0] for ln in path.read_text().split()] if path.exists() else []

    def containers(self) -> str:
        path = self.sb.state / "containers"
        return path.read_text() if path.exists() else ""

    # P0-1: a volume this run did not create is never removed -----------------------------

    def test_p0_a_catalog_volume_left_by_an_earlier_install_stops_a_fresh_install(self) -> None:
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        err = self.fails(self.sb.run("--yes"))
        t = self
        t.assertIn("a Docker volume named accession_accession-data already exists", err)
        t.assertIn("--use-existing-data", err)
        t.assertIn("--name accession-2", err)
        t.assertNotIn("docker compose down", err)
        t.assertEqual(self.volumes(), ["accession_accession-data"])
        t.assertFalse(self.sb.dir.exists())
        t.assertFalse(self.sb.calls_of("docker compose up") + self.sb.calls_of("docker compose run"))

    def test_p0_a_failed_fresh_install_keeps_a_volume_it_did_not_create(self) -> None:
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("up_fails")  # after `compose up --no-start` made the container and network
        err = self.fails(self.sb.run("--yes", "--use-existing-data"))
        t = self
        t.assertEqual(self.volumes(), ["accession_accession-data"])
        t.assertFalse([c for c in self.sb.calls() if "down -v" in c or "volume rm" in c])
        t.assertNotIn("accession|", self.containers(), "the container this run made is gone")
        t.assertIn("kept the Docker volume accession_accession-data", err)
        t.assertNotIn("accession doctor", err, "the helper is gone with the rest")
        # The catalog's backup made first stays (only the person removes it), with the record of it.
        kept = "accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip"
        t.assertIn(f"the backups it kept stay in ~/accession/backups ({kept}", err)
        t.assertEqual(sorted(p.name for p in self.sb.dir.rglob("*")), sorted([kept, "accession.record", "backups"]))

    def test_p0_a_failed_fresh_install_removes_the_volume_it_created(self) -> None:
        self.desktop()
        self.sb.set("run_fails")
        self.fails(self.sb.run("--yes"))
        self.assertIn("docker compose up --no-start", self.sb.calls())
        self.assertEqual(self.volumes(), [])
        self.assertEqual((self.sb.state / "networks").read_text().split(), [])
        self.assertNotIn("accession|", self.containers())
        self.assertFalse(self.sb.dir.exists())

    def test_p0_an_interrupted_fresh_install_keeps_an_existing_volume(self) -> None:
        self.needs_ps()
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("interrupt_up")
        result = self.sb.run("--yes", "--use-existing-data")
        t = self
        t.assertEqual(result.returncode, 130, result.stdout + result.stderr)
        t.assertIn("Stopped:", result.stderr)
        t.assertEqual(self.volumes(), ["accession_accession-data"])
        t.assertFalse(self.sb.dir.exists())

    def test_p0_an_interrupted_fresh_install_removes_only_what_it_made(self) -> None:
        self.needs_ps()
        self.desktop()
        self.sb.dir.mkdir()  # an empty directory made beforehand: it stays, empty
        self.sb.set("interrupt_up")
        result = self.sb.run("--yes")
        self.assertEqual(result.returncode, 130, result.stdout + result.stderr)
        self.assertEqual(self.volumes(), [])
        self.assertEqual(sorted(p.name for p in self.sb.dir.iterdir()), [])

    def test_p0_the_name_conflict_advice_never_says_compose_down(self) -> None:
        self.other_install()
        err = self.fails(self.sb.run("--yes"))
        self.assertNotIn("docker compose down", err)
        self.assertIn("--name accession-2", err)

    # P1-1, P2-1: rollback -----------------------------------------------------------------

    def rolled_forward(self) -> str:
        before = self.claimed_install_at("1.0.0-rc.0")
        self.ok(self.sb.helper("update"))
        return before

    def test_rollback_verifies_the_backup_and_keeps_a_safety_copy_first(self) -> None:
        before = self.rolled_forward()
        out = self.ok(self.sb.helper("rollback", tty="rollback\n"))
        t = self
        calls = self.sb.calls()
        old = "accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip"
        safety = "accession-backup-20260102T000000Z-0000abc2-kept-pre-rollback.zip"
        verify = calls.index(f"docker compose exec -T accession accession-admin restore /backups/{old} --verify-only --json")
        backup = [i for i, c in enumerate(calls) if c.startswith("docker compose run --rm --no-deps accession accession-admin backup --keep pre-rollback --op ")][0]
        stop = [i for i, c in enumerate(calls) if c.startswith("docker stop cid")][0]
        t.assertLess(verify, stop)
        t.assertLess(stop, backup)  # the safety copy is made once the app is stopped
        t.assertTrue([c for c in calls if c.startswith(f"docker compose run --rm --no-deps accession accession-admin restore /backups/{old} --no-migrate --force --op ")], calls)
        # What is lost, from when, and where the catalog as it is now is kept.
        t.assertIn("catalog changes and photos added since 2026-01-01 00:00 UTC (2 days ago)", out)
        t.assertIn(f"~/accession/backups/{safety}", out)
        t.assertIn(f"~/accession/accession update --version {VERSION}", out)
        t.assertIn(f"~/accession/accession restore {safety}", out)
        t.assertNotIn("accession-admin restore", out)
        t.assertEqual((self.sb.dir / "compose.yaml").read_text(), before)
        t.assertIn("Accession 1.0.0-rc.0 is back", out)
        t.assertIn(f"The helper stays the newer one ({VERSION})", out)
        t.assertFalse((self.sb.dir / "compose.yaml.before-rollback").exists())

    def test_rollback_without_a_terminal_does_not_suggest_yes(self) -> None:
        self.rolled_forward()
        err = self.fails(self.sb.helper("rollback"))
        self.assertIn("needs a terminal", err)
        self.assertNotIn("--yes", err)

    def test_rollback_stops_before_any_downtime_when_the_backup_does_not_verify(self) -> None:
        self.rolled_forward()
        self.sb.set("verify_fails")
        err = self.fails(self.sb.helper("rollback", tty="rollback\n"))
        self.assertIn("checksum mismatch", err)
        self.assertNotIn("docker compose stop", self.sb.calls())
        self.assertIn(VERSION, (self.sb.dir / "compose.yaml").read_text())

    def test_rollback_puts_the_tailnet_name_back(self) -> None:
        self.sb.set("ts_mode", "running")
        self.ok(self.sb.run("--yes", "--tailscale"))
        self.sb.set("claimed")
        self.sb.set_installed_image(IMAGE.replace(VERSION, "1.0.0-rc.0"))
        self.ok(self.sb.helper("update"))
        adds = self.sb.calls().count("docker compose exec -T accession accession-admin hosts add garage-agent.tail1234.ts.net")
        out = self.ok(self.sb.helper("rollback", tty="rollback\n"))
        t = self
        t.assertEqual(self.sb.calls().count("docker compose exec -T accession accession-admin hosts add garage-agent.tail1234.ts.net"), adds + 1)
        t.assertIn(f"The helper stays the newer one ({VERSION})", out)

    def test_a_rollback_interrupted_during_the_restore_still_finishes(self) -> None:
        self.needs_ps()
        before = self.rolled_forward()
        self.sb.set("interrupt_restore")
        result = self.sb.helper("rollback", tty="rollback\n")
        t = self
        # The restore runs to its end; then the helper stops, at the start step, with its way on.
        t.assertEqual(result.returncode, 130, result.stdout + result.stderr)
        t.assertIn("Stopped once the restore had finished", result.stderr)
        t.assertEqual(self.journal()[0], "completed")
        t.assertEqual(self.record()["op_step"], ["start"])
        t.assertEqual((self.sb.dir / "compose.yaml").read_text(), before)
        out = self.ok(self.sb.helper("rollback", "--finish"))
        t.assertIn("Accession 1.0.0-rc.0 is back", out)
        t.assertEqual(len(self.restore_runs()), 2)  # the second is the app's "already completed"

    def test_a_rollback_interrupted_before_the_restore_puts_the_newer_version_back(self) -> None:
        self.needs_ps()
        self.rolled_forward()
        current = (self.sb.dir / "compose.yaml").read_text()
        self.sb.set("interrupt_stop")
        result = self.sb.helper("rollback", tty="rollback\n")
        t = self
        t.assertEqual(result.returncode, 130, result.stdout + result.stderr)
        t.assertEqual((self.sb.dir / "compose.yaml").read_text(), current)
        t.assertFalse((self.sb.dir / "compose.yaml.before-rollback").exists())
        t.assertIn("nothing was restored", result.stderr)
        t.assertIn("~/accession/accession start", result.stderr)
        t.assertFalse((self.sb.state / "restored").exists())

    def test_a_rollback_whose_restore_fails_says_where_the_safety_copy_is(self) -> None:
        self.rolled_forward()
        self.sb.set("restore_fails")
        err = self.fails(self.sb.helper("rollback", tty="rollback\n"))
        # The catalog may be part-restored: nothing is started, the marker stays with both ways out.
        self.assertIn("1.0.0-rc.0", (self.sb.dir / "compose.yaml").read_text())
        self.assertIn("database is locked", err)
        self.assertIn("accession-backup-20260102T000000Z-0000abc2-kept-pre-rollback.zip", err)
        self.assertIn("rollback --finish", err)
        self.assertIn("rollback --undo", err)
        self.assertEqual(self.record()["op_step"], ["restore"])

    # P2-2: the same install under another path, and a moved one ---------------------------

    def test_the_same_install_under_another_spelling_of_its_path(self) -> None:
        real = self.sb.tmp / "real"
        real.mkdir()
        link = self.sb.tmp / "link"
        link.symlink_to(real)
        self.ok(self.sb.run("--yes", "--dir", str(link / "accession")))
        helper = real / "accession" / "accession"
        self.ok(self.sb.run("restart", script=helper))
        self.ok(self.sb.run("update", script=helper))
        self.assertFalse((self.sb.state / "taken_over").exists())

    def test_update_of_a_stopped_app_backs_up_with_the_old_version_first(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.ok(self.sb.helper("stop"))
        out = self.ok(self.sb.helper("update"))
        calls = self.sb.calls()
        backup = calls.index("docker compose run --rm --no-deps accession accession-admin backup --keep pre-update --json")
        self.assertLess(backup, max(i for i, c in enumerate(calls) if c.startswith("docker compose up -d")))
        self.assertIn("Backed up first: ~/accession/backups/accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip", out)
        self.assertEqual(self.record()["previous_backup"], ["accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip"])

    def test_update_before_setup_says_no_backup_is_needed(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.sb.set_installed_image(IMAGE.replace(VERSION, "1.0.0-rc.0"))
        out = self.ok(self.sb.helper("update"))
        self.assertIn("No backup needed: setup is not finished, so there is no catalog yet", out)
        self.assertFalse([c for c in self.sb.calls() if "accession-admin backup" in c])
        err = self.fails(self.sb.helper("rollback", tty="rollback\n"))
        self.assertIn("without a backup", err)

    def test_update_of_a_stopped_app_with_no_catalog(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.ok(self.sb.helper("stop"))
        self.sb.set("no_database")
        out = self.ok(self.sb.helper("update"))
        self.assertIn("No backup needed: there is no catalog yet", out)

    def test_update_with_no_backup_flag(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        out = self.ok(self.sb.helper("update", "--no-backup"))
        self.assertIn("without a backup (--no-backup)", out)
        self.assertFalse([c for c in self.sb.calls() if "accession-admin backup" in c])

    # P2-5: root-owned backups/ and data/ ---------------------------------------------------

    def mounts(self, *paths: Path) -> None:
        """Linux's mount table lists PATHS as mount points."""
        rows = "".join(f"36 35 0:31 / {os.path.realpath(p)} rw - nfs nas:/x rw\n" for p in paths)
        (self.sb.state / "mountinfo").write_text(rows)

    def test_hosts_passes_through_to_the_app(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.ok(self.sb.helper("hosts", "add", "nas.lan"))
        self.ok(self.sb.helper("hosts", "list"))
        calls = self.sb.calls()
        self.assertIn("docker compose exec -T accession accession-admin hosts add nas.lan", calls)
        self.assertIn("docker compose exec -T accession accession-admin hosts list", calls)
        self.assertIn("accession add nas.lan", (self.sb.state / "hosts").read_text())
        self.assertIn("needs a name", self.fails(self.sb.helper("hosts", "add")))
        self.assertIn("hosts list", self.ok(self.sb.helper("help")))

    def test_version_order_follows_semver_prerelease_rules(self) -> None:
        text = INSTALL_SH.read_text()
        start = text.index("version_lt() {")
        body = text[start : text.index("\n}\n", start) + 3]
        pairs = [
            ("1.0.0-rc.1", "1.0.0-beta.3", False), ("1.0.0-beta.3", "1.0.0-rc.1", True),
            ("1.0.0-alpha.9", "1.0.0-beta.1", True), ("1.0.0-rc.9", "1.0.0-rc.10", True),
            ("1.0.0-rc.1", "1.0.0", True), ("1.0.0", "1.0.0-rc.1", False),
            ("1.0.0-rc.1", "1.0.0-rc.1", False), ("0.9.9", "1.0.0-alpha.1", True),
            ("1.0.0-rc", "1.0.0-rc.1", True), ("1.2.0", "1.10.0", True),
            ("v1.0.0-rc.2", "1.0.0-rc.10", True), ("1.0.1", "1.0.0", False),
        ]  # fmt: skip
        script = body + "".join(f'if version_lt {a} {b}; then echo "{a} {b} 1"; else echo "{a} {b} 0"; fi\n' for a, b, _ in pairs)
        out = subprocess.run([self.shell, "-c", script], capture_output=True, text=True, check=True,
                             env={"PATH": REAL_PATH}).stdout.splitlines()
        self.assertEqual(out, [f"{a} {b} {int(lt)}" for a, b, lt in pairs])

    def test_docker_desktop_start_with_the_catalog_volume_missing_stops_plainly(self) -> None:
        self.desktop()
        self.ok(self.sb.run("--yes"))
        self.ok(self.sb.helper("stop"))
        self.sb.set("volumes", "")
        ups = len(self.sb.calls_of("docker compose up"))
        err = self.fails(self.sb.helper("start"))
        self.assertIn("the catalog's Docker volume accession_accession-data is missing", err)
        self.assertEqual(len(self.sb.calls_of("docker compose up")), ups)

    def assert_untouched(self, holder: str) -> None:
        """The other container's line is still there, and nothing was started or removed."""
        t = self
        t.assertIn(holder, self.containers())
        t.assertFalse(self.sb.calls_of("docker compose up"), "nothing started")
        t.assertFalse([c for c in self.sb.calls() if c.startswith("docker rm") or "--force-recreate" in c])
        t.assertFalse((self.sb.state / "taken_over").exists())

    # P0: a fresh install never replaces a container it did not make ------------------------

    def test_r3_another_apps_project_with_our_project_name_is_never_touched(self) -> None:
        shop = self.other_install(str(self.sb.tmp / "shop"), name="shop-db-1", project="accession",
                                  image="postgres:16", compose_file="docker-compose.yml")
        err = self.fails(self.sb.run("--yes"))
        t = self
        t.assertIn("shop-db-1", err)
        t.assertIn("postgres:16", err)
        self.assert_untouched(f"shop-db-1|accession|{shop}|postgres:16|")

    # P0: the helper carries on with its own moved install only when sure -------------------

    def moved_install(self) -> Path:
        self.ok(self.sb.run("--yes"))
        moved = self.sb.home / "accession-moved"
        self.sb.dir.rename(moved)
        return moved

    def set_holder(self, **fields: str) -> None:
        """Change the recorded container of this install (name accession): wd, project, image."""
        path = self.sb.state / "containers"
        out = []
        for line in path.read_text().splitlines():
            parts = (line.split("|") + ["", ""])[:5]
            if parts[0] == "accession":
                for key, value in fields.items():
                    parts[["name", "project", "wd", "image", "status"].index(key)] = value
            out.append("|".join(parts))
        path.write_text("\n".join(out) + "\n")

    def backups_now(self, n: int) -> None:
        for _ in range(n):
            self.ok(self.sb.helper("backup"))

    def test_r3_term_exits_143(self) -> None:
        self.needs_ps()
        self.desktop()
        self.sb.set("interrupt_up")
        self.sb.set("interrupt_up.sig", "TERM")
        result = self.sb.run("--yes")
        self.assertEqual(result.returncode, 143, result.stdout + result.stderr)
        self.assertFalse(self.sb.dir.exists())

    # P2.3: the printed --use-existing-data command attaches the intended volume ---------------

    def test_r3_the_printed_use_existing_data_command_works_verbatim(self) -> None:
        self.desktop()
        self.sb.set("volumes", "lab_accession-data|lab\n")
        target = self.sb.tmp / "somewhere"
        err = self.fails(self.sb.run("--yes", "--dir", str(target), "--name", "lab"))
        line = next(ln for ln in err.splitlines() if "use that catalog here:" in ln)
        cmd = shlex.split(line.split("use that catalog here:", 1)[1])
        self.assertEqual(cmd[:2], ["sh", str(INSTALL_SH)])
        self.ok(self.sb.run(*cmd[2:], "--yes"))
        self.assertEqual(self.volumes(), ["lab_accession-data"], "no new, empty volume")
        self.assertEqual((target / ".env").read_text().count("COMPOSE_PROJECT_NAME=lab\n"), 1)

    # P2.4: PUID=0 is replaced only together with handing the data over ------------------------

    def desktop_install_as_root(self) -> None:
        self.desktop()
        self.ok(self.sb.run("--yes"))
        env = self.sb.dir / ".env"
        env.write_text(env.read_text().replace("PUID=1000", "PUID=0").replace("PGID=1000", "PGID=0"))

    def test_r3_use_existing_data_backs_up_first(self) -> None:
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        out = self.ok(self.sb.run("--yes", "--use-existing-data"))
        calls = self.sb.calls()
        backup = calls.index("docker compose run --rm --no-deps accession accession-admin backup --keep pre-update --json")
        self.assertLess(backup, calls.index("docker compose up -d"))
        self.assertIn("Backed up first: ~/accession/backups/accession-backup-", out)

    def test_r8_use_existing_data_backs_up_a_volume_compose_did_not_make(self) -> None:
        """Found by install-e2e: a volume made by `docker volume create` has no Compose label; the
        one-off that backs it up before an install that adopts it is not "another install's"."""
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|\n")
        out = self.ok(self.sb.run("--yes", "--use-existing-data"))
        self.assertIn("Backed up first: ~/accession/backups/accession-backup-", out)

    def test_r3_use_existing_data_refuses_a_catalog_from_a_newer_version(self) -> None:
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("schema_newer")
        err = self.fails(self.sb.run("--yes", "--use-existing-data"))
        t = self
        t.assertIn("written by a newer Accession", err)
        t.assertNotIn("docker compose up -d", self.sb.calls())
        t.assertEqual(self.volumes(), ["accession_accession-data"])
        t.assertIn("The unfinished install was removed again", err)
        t.assertEqual(list((self.sb.tmp / "tmp").glob("accession-install.*")), [], "no copy left in TMPDIR")

    def test_r3_use_existing_data_says_when_the_catalog_belongs_to_another_user(self) -> None:
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("backup_denied")
        err = self.fails(self.sb.run("--yes", "--use-existing-data"))
        self.assertIn("the catalog in accession_accession-data belongs to another user than 1000:1000", err)
        self.assertIn("docker run --rm --user 0 --entrypoint chown -v accession_accession-data:/w", err)
        self.assertNotIn("docker compose up -d", self.sb.calls())
        self.assertFalse([c for c in self.sb.calls() if "--entrypoint chown" in c])

    def test_r3_use_existing_data_stops_when_the_backup_fails(self) -> None:
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("backup_fails")
        self.fails(self.sb.run("--yes", "--use-existing-data"))
        self.assertNotIn("docker compose up -d", self.sb.calls())
        self.assertEqual(self.volumes(), ["accession_accession-data"])

    # P3 --------------------------------------------------------------------------------------

    def test_r3_a_second_run_at_the_same_time_is_refused(self) -> None:
        self.ok(self.sb.run("--yes"))
        lock = self.sb.dir / ".accession.lock"
        lock.mkdir()
        (lock / "owner").write_text(f"pid={os.getpid()}\n")  # alive
        err = self.fails(self.sb.helper("update"))
        self.assertIn(f"another installer or helper command (pid {os.getpid()}", err)
        self.fails(self.sb.helper("stop"))
        (lock / "owner").write_text("pid=999999\n")  # gone: a stale lock
        self.ok(self.sb.helper("stop"))
        self.assertFalse(lock.exists())

    def test_r3_delete_data_never_splits_names_or_empties_mounts(self) -> None:
        self.ok(self.sb.run("--yes"))
        odd = self.sb.dir / "compose.yaml.before-x *"
        odd.write_text("mine")
        mine = self.sb.dir / "compose.yaml.before-mine"
        mine.write_text("mine too")
        (self.sb.dir / "backups" / "keep.zip").write_text("on the NAS")
        self.mounts(self.sb.dir / "backups")
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        t = self
        t.assertTrue(odd.exists() and mine.exists(), "the person's own files")
        t.assertTrue((self.sb.dir / "backups" / "keep.zip").exists(), "a mount point is never emptied")
        t.assertIn("backups/ (a mount point, or a mount is below it)", out)
        t.assertFalse((self.sb.dir / "data").exists())
        t.assertFalse((self.sb.dir / "compose.yaml").exists())

    def test_r3_delete_data_does_not_follow_a_data_link(self) -> None:
        elsewhere = self.sb.tmp / "disk" / "data"
        elsewhere.mkdir(parents=True)
        (elsewhere / "db").mkdir()
        self.ok(self.sb.run("--yes"))
        shutil.rmtree(self.sb.dir / "data")
        (self.sb.dir / "data").symlink_to(elsewhere)
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertTrue((elsewhere / "db").exists())
        self.assertTrue((self.sb.dir / "data").is_symlink())
        self.assertIn("data/ (a link)", out)

    def test_r3_the_clean_up_finishes_when_the_directory_it_made_is_not_empty(self) -> None:
        self.desktop()
        self.sb.set("drop_file", str(self.sb.dir / "notes.txt"))  # written there meanwhile
        self.sb.set("run_fails")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("The unfinished install was removed again", err)
        self.assertEqual(sorted(p.name for p in self.sb.dir.iterdir()), ["notes.txt"])

    def test_r3_one_character_names_are_refused(self) -> None:
        err = self.fails(self.sb.run("--yes", "--name", "a"))
        self.assertIn("--name needs a name", err)

    def test_r3_printed_paths_with_spaces_are_quoted(self) -> None:
        d = self.sb.tmp / "my accession"
        self.ok(self.sb.run("--yes", "--dir", str(d)))
        self.sb.set("claimed")
        compose = d / "compose.yaml"
        compose.write_text(compose.read_text().replace(VERSION, "1.0.0-rc.0", 1))
        self.ok(self.sb.run("update", script=d / "accession"))
        out = self.ok(self.sb.run("rollback", tty="rollback\n", script=d / "accession"))
        self.assertIn(f"then: '{d}/accession' restore accession-backup-", out)

    # ===================================================== round 4: the record and what it rules

    def record(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        path = self.sb.dir / "accession.record"
        for ln in path.read_text().splitlines() if path.exists() else []:
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                out.setdefault(k, []).append(v)
        return out

    def add_container(self, line: str) -> None:
        with (self.sb.state / "containers").open("a") as f:
            f.write(line + "\n")

    def container_ids(self) -> list[str]:
        path = self.sb.state / "containers"
        return [ln.split("|")[5] for ln in path.read_text().splitlines() if ln] if path.exists() else []

    def test_r4_record_lists_what_a_fresh_install_made(self) -> None:
        self.ok(self.sb.run("--yes"))
        r = self.record()
        self.assertEqual(r["project"], ["accession"])
        self.assertEqual(r["state"], ["installed"])
        self.assertEqual(r["catalog"], ["bind:data"])
        self.assertEqual(r["network"], ["accession_default"])
        self.assertEqual(r["container_id"], ["cid0001"])
        self.assertEqual(sorted(r["dir"]), ["backups", "data"])
        self.assertEqual(sorted(r["file"]), [".env", ".env.example", "accession", "compose.yaml"])
        text = (self.sb.dir / "accession.record").read_text()
        for word in ("TOKEN", "SECRET", "PASSWORD"):
            self.assertNotIn(word, text.upper().replace("# WRITTEN BY THE INSTALLER AND THE HELPER; NO SECRETS.", ""))
        env = (self.sb.dir / ".env").read_text()
        for key in ("ACCESSION_MADE", "ACCESSION_KEEP", "ACCESSION_PREVIOUS", "ACCESSION_TAILSCALE"):
            self.assertNotIn(key, env)
        self.assertFalse(list(self.sb.dir.glob("*.tmp.*")))

    def test_r4_every_compose_call_is_pinned_whatever_the_shell_exports(self) -> None:
        elsewhere = self.sb.tmp / "elsewhere.yaml"
        elsewhere.write_text("services: {}\n")
        hostile = {"COMPOSE_FILE": str(elsewhere), "COMPOSE_PROJECT_NAME": "other", "COMPOSE_PROFILES": "x"}
        self.ok(self.sb.run("--yes", extra_env=hostile))
        self.ok(self.sb.helper("restart", extra_env=hostile))
        d = str(self.sb.dir)
        compose = [c for c in self.sb.raw_calls() if c.startswith("docker compose ") and " version" not in c]
        self.assertTrue(compose)
        for c in compose:
            self.assertIn(f"-p accession --project-directory {d} -f {d}/compose.yaml", c, c)
        self.assertFalse((self.sb.state / "compose_env_seen").read_text().strip())

    def test_r4_a_compose_override_is_given_explicitly(self) -> None:
        self.ok(self.sb.run("--yes"))
        (self.sb.dir / "compose.override.yaml").write_text("services: {}\n")
        self.ok(self.sb.helper("restart"))
        d = str(self.sb.dir)
        self.assertIn(f"-f {d}/compose.override.yaml", self.sb.raw_calls()[-3] + " ".join(self.sb.raw_calls()))

    def test_r4_fresh_install_refuses_a_live_container_made_from_its_directory(self) -> None:
        # A hand-made container whose catalog is outside data/ (../x-data:/data): the directory
        # holds nothing of it, but Docker says it was made from there.
        self.sb.dir.mkdir()
        x = self.sb.tmp / "x-data"
        x.mkdir()
        # Its own Compose name (a top-level `name:`) and container name: only its directory ties it here.
        self.add_container(f"hand|hand|{self.sb.dir}|{IMAGE}|running|c-hand|bind::{x};||0")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("container hand", err)
        self.assertIn("docker rm -f hand", err)
        self.assertNotIn("--name accession-2", err)  # another name would not free the directory
        self.assertIn("c-hand", self.container_ids())
        self.assertFalse([c for c in self.sb.calls() if c.startswith("docker compose up")])
        self.assertFalse((self.sb.dir / ".env").exists())

    def test_r4_a_name_held_elsewhere_is_refused_with_choices_that_pass(self) -> None:
        other = self.sb.tmp / "other"
        other.mkdir()
        # `docker run --name accession`: no Compose project, nothing of this directory; only the name.
        self.add_container(f"accession|||nginx:1|running|c-accession|bind::{other};||0")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("--name accession-2", err)
        self.assertIn("c-accession", self.container_ids())
        # Found by install-e2e: with --name given, "another directory" kept the held name, which
        # the same check refuses. Only choices that pass are offered.
        err = self.fails(self.sb.run("--yes", "--name", "accession"))
        self.assertIn("--name accession-2", err)
        self.assertNotRegex(err, r"(?m)--name accession$")
        self.ok(self.sb.run("--yes", "--name", "accession-2"))
        self.assertIn("c-accession", self.container_ids())

    def test_r4_helper_refuses_when_another_container_mounts_the_data(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.add_container(f"sneaky|||{IMAGE}|running|c-sneaky|bind::{self.sb.dir}/data/db;||0")
        for cmd in ("start", "stop", "restart", "backup", "uninstall"):
            with self.subTest(cmd=cmd):
                err = self.fails(self.sb.helper(cmd, "--yes") if cmd == "uninstall" else self.sb.helper(cmd))
                self.assertIn("container sneaky", err)
                self.assertIn("docker rm -f sneaky", err)
        self.assertIn("c-sneaky", self.container_ids())
        self.assertIn("cid0001", self.container_ids())
        self.ok(self.sb.helper("status"))  # reading commands still work

    def test_r4_a_member_of_the_project_from_elsewhere_is_a_conflict(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.add_container(f"sidecar|accession|{self.sb.tmp}")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn('container sidecar', err)

    def test_r4_docker_that_cannot_list_changes_nothing(self) -> None:
        self.sb.set("ps_fails")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("could not list Docker's containers", err)
        self.assertFalse((self.sb.dir / ".env").exists())

    def test_r4_a_container_recreated_by_hand_is_recorded_again(self) -> None:
        self.ok(self.sb.run("--yes"))
        c = self.sb.state / "containers"
        c.write_text(c.read_text().replace("cid0001", "c-byhand"))
        out = self.ok(self.sb.helper("restart"))
        self.assertIn("Recorded Accession's container again", out)
        self.assertEqual(self.record()["container_id"], ["c-byhand"])

    def test_r4_hand_made_installs_are_refused(self) -> None:
        for name in ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml", "data"):
            with self.subTest(name=name):
                shutil.rmtree(self.sb.dir, ignore_errors=True)
                self.sb.dir.mkdir()
                if name == "data":
                    (self.sb.dir / "data").mkdir()
                else:
                    (self.sb.dir / name).write_text("services: {}\n")
                err = self.fails(self.sb.run("--yes"))
                self.assertIn("made by hand", err)
                self.assertIn("step 0a", err)
                self.assertFalse((self.sb.dir / "accession.record").exists())
                self.assertFalse((self.sb.dir / ".env").exists())

    def test_r4_a_directory_with_other_files_is_refused(self) -> None:
        self.sb.dir.mkdir()
        (self.sb.dir / "notes.txt").write_text("mine")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("holds other files (notes.txt)", err)

    # ----------------------------------------------------------------- kept archives (D5)

    def updated(self, **stub: str) -> str:
        self.claimed_install_at("1.0.0-rc.0")
        for k, v in stub.items():
            self.sb.set(k, v)
        return self.ok(self.sb.helper("update"))

    def test_r4_the_update_backup_is_kept_by_the_app_and_recorded(self) -> None:
        out = self.updated()
        kept = "accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip"
        self.assertIn("docker compose exec -T accession accession-admin backup --keep pre-update --json", self.sb.calls())
        self.assertIn(f"Backed up first: ~/accession/backups/{kept}", out)
        r = self.record()
        self.assertEqual(r["previous_backup"], [kept])
        self.assertIn(f"{kept}|/backups/{kept}|pre-update|11", r["kept"])
        st = self.ok(self.sb.helper("status"))
        self.assertIn(f"~/accession/backups/{kept} (11 bytes) (rollback restores it)", st)
        self.assertIn(f"remove: rm ~/accession/backups/{kept}", st)

    def test_r4_retention_never_reaches_a_kept_archive(self) -> None:
        self.updated(retention="2")
        for _ in range(5):
            self.ok(self.sb.helper("backup"))
        names = sorted(p.name for p in (self.sb.dir / "backups").iterdir())
        self.assertIn("accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip", names)
        self.assertEqual(len([n for n in names if "-kept-" not in n]), 2)

    def test_r4_kept_archives_elsewhere_are_found_by_the_apps_answer(self) -> None:
        out = self.updated(backup_dest="/elsewhere")
        kept = "accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip"
        self.assertIn(f"/elsewhere/{kept} (in the app's container)", out)
        self.assertTrue((self.sb.state / "mnt" / "elsewhere" / kept).exists())
        st = self.ok(self.sb.helper("status"))
        self.assertIn(f"docker compose -p accession --project-directory ~/accession -f ~/accession/compose.yaml --env-file ~/accession/.env exec accession rm -- /elsewhere/{kept}", st)
        self.ok(self.sb.helper("rollback", "--yes"))
        self.assertIn(f"/elsewhere/{kept}", (self.sb.state / "restored").read_text())

    def test_r4_the_helper_never_deletes_an_archive(self) -> None:
        self.updated()
        self.ok(self.sb.helper("rollback", "--yes"))
        names = sorted(p.name for p in (self.sb.dir / "backups").rglob("*.zip"))
        self.assertEqual(
            names,
            [
                "accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip",
                "accession-backup-20260102T000000Z-0000abc2-kept-pre-rollback.zip",
            ],
        )
        self.assertFalse([p for p in (self.sb.dir / "backups").iterdir() if p.is_dir()])

    # --------------------------------------------------------------- operation marker (D6)

    def kill_at(self, when: str) -> None:
        self.sb.set(f"interrupt_{when}")
        self.sb.set(f"interrupt_{when}.sig", "KILL")

    def assert_marker(self, op: str, step: str) -> None:
        r = self.record()
        self.assertEqual((r.get("op"), r.get("op_step")), ([op], [step]))
        for cmd in ("start", "stop", "restart"):
            err = self.fails(self.sb.helper(cmd))
            self.assertIn(f"{op} --finish", err)
            self.assertIn(f"{op} --undo", err)
        # A backup is allowed meanwhile (it needs the app running, and says so when it is not).
        bk = self.sb.helper("backup")
        self.assertNotIn(f"{op} --finish", bk.stdout + bk.stderr)
        self.assertIn("nothing was changed", self.fails(self.sb.helper("update")))
        st = self.sb.helper("status").stdout
        self.assertTrue(st.startswith("Accession in "), st)
        self.assertIn("did not finish", st)
        self.assertIn("Unfinished operation", self.sb.helper("doctor").stdout)

    def test_r4_an_update_killed_while_starting_can_be_finished(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.kill_at("up")
        self.fails(self.sb.helper("update"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)  # KILL: no trap ran
        self.assert_marker("update", "start")
        self.ok(self.sb.helper("update", "--finish"))
        self.assertNotIn("op", self.record())
        self.assertIn(VERSION, (self.sb.dir / "compose.yaml").read_text())

    def test_r4_an_update_killed_while_starting_can_be_undone(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.kill_at("up")
        self.fails(self.sb.helper("update"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        out = self.ok(self.sb.helper("update", "--undo"))
        self.assertIn("Accession 1.0.0-rc.0 is back", out)
        self.assertNotIn("op", self.record())

    def rollback_killed_at(self, when: str) -> None:
        self.updated()
        self.kill_at(when)
        self.fails(self.sb.helper("rollback", "--yes"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)

    def test_r4_a_rollback_killed_at_each_step_reports_and_finishes(self) -> None:
        for when, step in (("stop", "stop"), ("restore", "restore"), ("up", "start")):
            with self.subTest(when=when):
                self.tearDown()
                self.setUp()
                self.rollback_killed_at(when)
                self.assert_marker("rollback", step)
                out = self.ok(self.sb.helper("rollback", "--finish"))
                self.assertIn("Accession 1.0.0-rc.0 is back", out)
                self.assertNotIn("op", self.record())
                self.assertIn("1.0.0-rc.0", (self.sb.dir / "compose.yaml").read_text())

    def test_r4_the_marker_is_written_whole(self) -> None:
        """Found on real Docker: a KILL between two record writes left op=rollback without the
        copy of compose.yaml it names, and `rollback --finish` then had nothing to put in place.
        Every version of the record (each `mv` into place) is kept: the marker is all or nothing."""
        for cmd in (("rollback", "--yes"), ("update",)):
            with self.subTest(cmd=cmd[0]):
                self.tearDown()
                self.setUp()
                self.updated() if cmd[0] == "rollback" else self.claimed_install_at("1.0.0-rc.0")
                rec = self.sb.dir / "accession.record"
                snaps = self.sb.state / "snaps"
                q = shlex.quote
                (self.sb.bin / "mv").unlink()  # a link to the real mv: never written through
                self.sb._stub("mv", f'#!/bin/sh\n{q(shutil.which("mv") or "/bin/mv")} "$@" || exit $?\n'
                              'for a in "$@"; do last="$a"; done\n'
                              f'if [ "$last" = {q(str(rec))} ]; then {{ cat "$last"; echo "--"; }} >>{q(str(snaps))}; fi\n')
                self.ok(self.sb.helper(*cmd))
                for snap in snaps.read_text().split("--\n"):
                    keys = dict(ln.split("=", 1) for ln in snap.splitlines() if "=" in ln)
                    if keys.get("op"):
                        self.assertTrue(keys.get("op_step") and keys.get("op_copy") and keys.get("op_to"), snap)

    def test_r4_a_rollback_killed_at_each_step_can_be_undone(self) -> None:
        for when in ("stop", "restore", "up"):
            with self.subTest(when=when):
                self.tearDown()
                self.setUp()
                self.rollback_killed_at(when)
                out = self.ok(self.sb.helper("rollback", "--undo"))
                self.assertIn(f"Accession {VERSION} is running", out)
                self.assertNotIn("op", self.record())
                self.assertIn(VERSION, (self.sb.dir / "compose.yaml").read_text())

    def test_r4_a_failed_restore_keeps_the_marker_with_both_ways_out(self) -> None:
        self.updated()
        self.sb.set("restore_fails")
        err = self.fails(self.sb.helper("rollback", "--yes"))
        self.assertIn("part-restored", err)
        self.assertIn("rollback --finish", err)
        self.assertIn("safety copy from 2026-01-02 00:00 UTC", err)
        (self.sb.state / "restore_fails").unlink()
        out = self.ok(self.sb.helper("rollback", "--undo"))
        self.assertIn("with the catalog from the safety copy", out)
        restored = (self.sb.state / "restored").read_text()
        self.assertIn("kept-pre-rollback.zip", restored)

    def test_r4_the_installer_refuses_while_an_operation_is_unfinished(self) -> None:
        self.rollback_killed_at("stop")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("rollback --finish", err)

    # ------------------------------------------------------------- owners of the data (D7)

    def test_r4_data_another_user_owns_stops_before_anything_changes(self) -> None:
        before = self.claimed_install_at("1.0.0-rc.0")
        self.sb.fake_data_owner(0, 0)
        err = self.fails(self.sb.helper("update"))
        self.assertIn("belongs to UID 0", err)
        self.assertRegex(err, r"sudo chown -R 1000:1000 \S*accession/data\n")  # ~/ or the real path
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), before)
        self.assertFalse([c for c in self.sb.calls() if "--keep" in c])
        self.assertFalse([c for c in self.sb.calls() if c.startswith(("chown", "docker run"))])

    def test_r4_puid_0_is_left_as_it_is_with_a_note(self) -> None:
        self.ok(self.sb.run("--yes"))
        env = (self.sb.dir / ".env").read_text().replace("PUID=1000", "PUID=0").replace("PGID=1000", "PGID=0")
        (self.sb.dir / ".env").write_text(env)
        out = self.ok(self.sb.helper("update"))
        self.assertIn("PUID=0", out)
        self.assertEqual(self.sb.dotenv()["PUID"], "0")
        self.assertIn("PUID=0: the app runs as root", self.sb.helper("doctor").stdout)

    def test_r4_backups_another_user_owns_is_a_note_only(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.sb.fake_data_owner(1000, 1000)
        self.sb.set("backups_owner", "0 0")
        res = self.sb.helper("update")
        self.ok(res)
        self.assertIn("backups belongs to UID 0", res.stderr)

    # ------------------------------------------------------------------- the lock (D8)

    def lock_owner(self, pid: int, start: str) -> Path:
        lk = self.sb.dir / ".accession.lock"
        lk.mkdir(parents=True)
        (lk / "owner").write_text(f"pid={pid}\nstart={start}\ncommand=update\nsince=then\n")
        return lk

    def own_start(self) -> str:
        if Path("/proc/self/stat").exists():
            return ""  # proc_start reads /proc on Linux: the test cannot fake a match there
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True, env={"LC_ALL": "C", "PATH": REAL_PATH})
        return " ".join(out.stdout.split())

    def test_r4_temp_files_of_a_killed_run_go_with_the_next_locked_command(self) -> None:
        # Found on real Docker: a KILL between a temp file's write and its `mv` left it behind,
        # and `uninstall --delete-data` (which deletes only recorded items) left it too.
        self.ok(self.sb.run("--yes"))
        left = ["accession.record.tmp.4242", ".env.tmp.4242", "compose.yaml.new", "compose.yaml.before-1.0.0-rc.0.new"]
        for n in left:
            (self.sb.dir / n).write_text("half\n")
        (self.sb.dir / "notes.new").write_text("mine\n")
        self.ok(self.sb.helper("status"))  # reading commands take no lock and change nothing
        self.assertTrue(all((self.sb.dir / n).exists() for n in left))
        self.ok(self.sb.helper("restart"))
        self.assertEqual([n for n in left if (self.sb.dir / n).exists()], [])
        self.assertTrue((self.sb.dir / "notes.new").exists())

    def test_r4_a_lock_whose_pid_is_now_another_process_is_stale(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.lock_owner(os.getpid(), "Thu Jan  1 00:00:00 1970@not-this-one")
        self.ok(self.sb.helper("restart"))
        self.assertFalse((self.sb.dir / ".accession.lock").exists())

    def test_r4_a_live_lock_refuses_and_prints_the_clearing_command(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.lock_owner(os.getpid(), self.own_start())
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("rm -rf ~/accession/.accession.lock", err)
        # Reading commands take no lock.
        for cmd in (("status",), ("doctor",), ("logs",), ("agent", "list")):
            res = self.sb.helper(*cmd)
            self.assertNotIn(".accession.lock", res.stderr, cmd)

    def test_r4_a_read_only_install_directory_is_said_so(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.sb.dir.chmod(0o555)
        try:
            err = self.fails(self.sb.helper("restart"))
        finally:
            unlock(self.sb.dir)
        self.assertIn("is read-only", err)

    # ------------------------------------------------------------- uninstall --delete-data

    def test_r4_delete_data_skips_anything_with_a_mount_below_it(self) -> None:
        self.ok(self.sb.run("--yes"))
        nas = self.sb.dir / "backups" / "nas"
        nas.mkdir()
        (nas / "keep.zip").write_text("x")
        (self.sb.state / "mountinfo").write_text(f"36 35 0:31 / {os.path.realpath(nas)} rw,relatime - nfs nas:/x rw\n")
        res = self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n")
        self.ok(res)
        self.assertTrue((nas / "keep.zip").exists())
        self.assertFalse((self.sb.dir / "data").exists())
        self.assertIn("a mount point, or a mount is below it", res.stdout)

    def test_r4_delete_data_reads_mount_where_there_is_no_mountinfo(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.sb.set("mounts", f"nas:/x on {os.path.realpath(self.sb.dir)}/backups type nfs (rw)\n")
        (self.sb.dir / "backups" / "a.zip").write_text("x")
        res = self.sb.helper(
            "uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n",
            extra_env={"ACCESSION_MOUNTINFO": str(self.sb.tmp / "none")},
        )
        self.ok(res)
        self.assertTrue((self.sb.dir / "backups" / "a.zip").exists())

    def test_r4_delete_data_deletes_a_plain_backups_folder_where_mount_is_read(self) -> None:
        # Found on real macOS: BSD sed refused the script that reads `mount`, every folder then
        # counted as a mount point, and delete-data never deleted backups/.
        self.ok(self.sb.run("--yes"))
        self.sb.set("mounts", "/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n"
                    "map auto_home on /System/Volumes/Data/home (autofs, automounted, nobrowse)\n"
                    "nas:/x on /mnt/nas type nfs (rw)\n")
        (self.sb.dir / "backups" / "a.zip").write_text("x")
        res = self.sb.helper(
            "uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n",
            extra_env={"ACCESSION_MOUNTINFO": str(self.sb.tmp / "none")},
        )
        self.ok(res)
        self.assertFalse((self.sb.dir / "backups").exists(), res.stdout + res.stderr)
        self.assertNotIn("sed:", res.stderr)

    def test_r4_delete_data_deletes_only_what_the_record_lists(self) -> None:
        self.ok(self.sb.run("--yes"))
        (self.sb.dir / "notes.txt").write_text("mine")
        self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertEqual(sorted(p.name for p in self.sb.dir.iterdir()), ["notes.txt"])

    def test_r4_delete_data_leaves_a_backups_folder_another_install_uses(self) -> None:
        self.ok(self.sb.run("--yes"))
        (self.sb.dir / "backups" / "theirs.zip").write_text("x")
        self.add_container(f"other|other|{self.sb.tmp}|{IMAGE}|running|c-other|bind::{self.sb.dir}/backups;||0")
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertIn("another container uses it", out)
        self.assertTrue((self.sb.dir / "backups" / "theirs.zip").exists())

    # ------------------------------------------------------------------------- smaller

    def test_r4_an_update_never_overwrites_an_existing_copy(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        mine = self.sb.dir / "compose.yaml.before-1.0.0-rc.0"
        mine.write_text("mine")
        self.ok(self.sb.helper("update"))
        self.assertEqual(mine.read_text(), "mine")
        self.assertTrue((self.sb.dir / "compose.yaml.before-1.0.0-rc.0-2").exists())

    def test_r4_only_accessions_repository_counts_as_accessions_image(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.sb.set_release_image("ghcr.io/someone/accession-fork:9.9.9")
        err = self.fails(self.sb.helper("update"))
        self.assertIn("not Accession's", err)

    def test_r4_names_that_the_installer_uses_or_docker_refuses_are_refused(self) -> None:
        for name in ("a", "x" * 41, "Lab"):
            with self.subTest(name=name):
                err = self.fails(self.sb.run("--yes", "--name", name))
                self.assertIn("2 to 40", err)

    def test_r4_a_failed_first_install_leaves_no_lock_or_temp_dir(self) -> None:
        self.sb.set("up_fails")
        self.fails(self.sb.run("--yes"))
        self.assertFalse(self.sb.dir.exists())
        self.assertFalse(list((self.sb.tmp / "tmp").iterdir()))

    def test_r4_the_clean_up_goes_on_when_docker_cannot_remove_the_container(self) -> None:
        self.sb.set("up_fails")
        self.sb.set("rm_fails")
        err = self.fails(self.sb.run("--yes"))
        cid = self.container_ids()[0]
        self.assertIn(f"could not remove its container ({cid}): docker rm -f {cid}", err)
        self.assertNotIn("nothing is left behind", err)
        self.assertFalse((self.sb.dir / "compose.yaml").exists())
        self.assertFalse((self.sb.dir / ".accession.lock").exists())

    # ----------------------------------------------------- round 5: the one guarded restore (S1)

    SAFETY2 = "accession-backup-20260102T000000Z-0000abc2-kept-pre-rollback.zip"
    PRE1 = "accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip"

    def backups_made(self) -> int:
        p = self.sb.state / "backups"
        return int(p.read_text()) if p.exists() else 0

    def restore_runs(self) -> list[int]:
        return [i for i, c in enumerate(self.sb.calls()) if c.startswith("docker compose run --rm --no-deps accession accession-admin restore /")
                and "--verify-only" not in c]

    def test_r5_the_safety_copy_is_made_after_the_prompt_and_the_stop(self) -> None:
        """P1-1: what is added while the prompt waits must be in the safety copy, so the copy is
        made after the confirmation and the stop, by a one-off container."""
        self.rolled_forward()
        out = self.ok(self.sb.helper("rollback", tty="rollback\n"))
        calls = self.sb.calls()
        verify = calls.index(f"docker compose exec -T accession accession-admin restore /backups/{self.PRE1} --verify-only --json")
        stop = [i for i, c in enumerate(calls) if c.startswith("docker stop cid")][0]
        safety = [i for i, c in enumerate(calls) if c.startswith("docker compose run --rm --no-deps accession accession-admin backup --keep pre-rollback --op ")][0]
        restore = self.restore_runs()[0]
        self.assertLess(verify, stop)
        self.assertLess(stop, safety)
        self.assertLess(safety, restore)
        self.assertLess(out.index("This puts Accession 1.0.0-rc.0 back"), out.index(f"Safety copy: ~/accession/backups/{self.SAFETY2}"))
        self.assertEqual(self.record()["return_backup"], [self.SAFETY2])

    def test_r5_the_way_back_is_a_helper_command_through_the_same_restore(self) -> None:
        """P2-6 / S1d: the way back is `accession restore NAME`, never a raw `docker compose run`."""
        self.updated()
        out = self.ok(self.sb.helper("rollback", "--yes"))
        self.assertIn(f"~/accession/accession restore {self.SAFETY2}", out)
        self.assertNotIn("docker compose run", out)
        self.ok(self.sb.helper("update"))
        n = self.backups_made()
        out = self.ok(self.sb.helper("restore", self.SAFETY2, "--yes"))
        self.assertIn(f"with the catalog from {self.SAFETY2}", out)
        self.assertEqual(self.backups_made(), n + 1)  # the catalog it replaces is kept first
        snap = [p.name for p in (self.sb.dir / "backups").iterdir() if p.name.endswith("-kept-pre-restore.zip")]
        self.assertEqual(len(snap), 1, snap)
        self.assertIn(f"To go back to it: ~/accession/accession restore {snap[0]}", out)
        self.assertEqual((self.sb.state / "restored").read_text().splitlines()[-1], f"/backups/{self.SAFETY2}")
        run = self.sb.calls()[self.restore_runs()[-1]]
        self.assertIn(f"restore /backups/{self.SAFETY2} --force --op ", run)
        self.assertNotIn("op", self.record())

    def test_r5_restore_takes_only_a_backup_of_this_install(self) -> None:
        self.updated()
        err = self.fails(self.sb.helper("restore", "notes.txt", "--yes"))
        self.assertIn("not a backup archive", err)
        err = self.fails(self.sb.helper("restore", "accession-backup-20990101T000000Z-00000000.zip", "--yes"))
        self.assertIn("there is no backup", err)
        err = self.fails(self.sb.helper("restore", self.PRE1))
        self.assertIn("needs a terminal", err)
        self.assertNotIn("op", self.record())

    def test_r5_rollback_undo_after_the_restore_keeps_what_is_there_first(self) -> None:
        """P1-2: a rollback killed at its start step, the old version then used: --undo keeps the
        catalog as it is first and says where; it never says that nothing is lost."""
        self.rollback_killed_at("up")
        st = self.sb.helper("status").stdout
        self.assertNotIn("nothing is lost", st.split("Undo it:")[1])
        n = self.backups_made()
        out = self.ok(self.sb.helper("rollback", "--undo"))
        self.assertEqual(self.backups_made(), n + 1)
        snap = f"accession-backup-202601{n + 1:02d}T000000Z-0000abc{n + 1:x}-kept-pre-restore.zip"
        self.assertTrue((self.sb.dir / "backups" / snap).exists())
        self.assertIn(f"The catalog as it was just before (with 1.0.0-rc.0) is kept: ~/accession/backups/{snap}", out)
        self.assertIn(f"The rollback was undone: Accession {VERSION} is running", out)
        calls = self.sb.calls()
        snap_at = [i for i, c in enumerate(calls) if c.startswith("docker compose run --rm --no-deps accession accession-admin backup --keep pre-restore --op ")][0]
        self.assertLess(snap_at, self.restore_runs()[-1])
        self.assertEqual((self.sb.state / "restored").read_text().splitlines()[-1], f"/backups/{self.SAFETY2}")
        self.assertIn(VERSION, (self.sb.dir / "compose.yaml").read_text())
        self.assertNotIn("op", self.record())

    def test_r5_a_stop_that_docker_does_not_carry_out_restores_nothing(self) -> None:
        self.updated()
        self.sb.set("stop_ignored")
        err = self.fails(self.sb.helper("rollback", "--yes"))
        self.assertIn("did not stop Accession", err)
        self.assertEqual(self.record()["op_step"], ["stop"])
        self.assertFalse(self.restore_runs())
        self.assertFalse(self.sb.calls_of("docker compose run --rm --no-deps accession accession-admin backup"))

    def test_r5_update_undo_never_clears_the_marker_before_the_rollback(self) -> None:
        """(g): update --undo at the start step became a rollback after clearing the marker; a
        kill before the rollback wrote its own left nothing to finish."""
        self.claimed_install_at("1.0.0-rc.0")
        self.kill_at("up")
        self.fails(self.sb.helper("update"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        self.kill_at("backup")
        self.fails(self.sb.helper("update", "--undo"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        self.assertEqual(self.record().get("op"), ["rollback"])
        out = self.ok(self.sb.helper("rollback", "--finish"))
        self.assertIn("Accession 1.0.0-rc.0 is back", out)

    def test_r5_update_undo_whose_copy_cannot_be_written_changes_nothing(self) -> None:
        """R1 / S4: `cp X && mv` at statement level went on after a failed cp: the copy dropped,
        the marker cleared, the new version started, and 'The update was undone' printed."""
        self.claimed_install_at("1.0.0-rc.0")
        self.kill_at("up")
        self.fails(self.sb.helper("update"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        rec = self.sb.dir / "accession.record"
        rec.write_text(rec.read_text().replace("op_step=start", "op_step=swap"))
        copy = self.record()["op_copy"][0]
        (self.sb.bin / "cp").unlink()
        self.sb._stub("cp", '#!/bin/sh\nfor a in "$@"; do last="$a"; done\n'
                      'case "$last" in */compose.yaml.new) echo "cp: write error: No space left on device" >&2; exit 1 ;; esac\n'
                      f'exec {shlex.quote(shutil.which("cp") or "/bin/cp")} "$@"\n')
        err = self.fails(self.sb.helper("update", "--undo"))
        self.assertIn("could not write compose.yaml", err)
        self.assertTrue((self.sb.dir / copy).exists())
        self.assertEqual(self.record()["op"], ["update"])

    def test_r5_backup_runs_while_an_operation_is_unfinished(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        rec = self.sb.dir / "accession.record"
        rec.write_text(rec.read_text() + "op=update\nop_step=start\nop_from=1.0.0-rc.0\nop_to=" + VERSION + "\n")
        out = self.ok(self.sb.helper("backup"))
        self.assertIn("Backup saved", out)

    def test_r5_printed_commands_do_not_depend_on_the_callers_compose_settings(self) -> None:
        self.updated(backup_dest="/elsewhere")
        st = self.ok(self.sb.helper("status"))
        line = [ln for ln in st.splitlines() if "remove:" in ln][0]
        self.assertIn("docker compose -p accession --project-directory ~/accession -f ~/accession/compose.yaml", line)
        self.assertIn("--env-file ~/accession/.env exec accession rm -- /elsewhere/", line)
        self.assertNotIn("cd ", line)

    def test_r5_compose_yaml_stays_readable_after_a_rollback_and_its_undo(self) -> None:
        self.updated()
        self.ok(self.sb.helper("rollback", "--yes"))
        self.assertEqual((self.sb.dir / "compose.yaml").stat().st_mode & 0o777, 0o644)
        self.ok(self.sb.helper("update"))
        self.sb.set("restore_fails")
        self.fails(self.sb.helper("rollback", "--yes"))
        (self.sb.state / "restore_fails").unlink()
        self.ok(self.sb.helper("rollback", "--undo"))
        self.assertEqual((self.sb.dir / "compose.yaml").stat().st_mode & 0o777, 0o644)

    def test_r5_clearing_the_marker_leaves_no_blank_lines(self) -> None:
        self.updated()
        self.ok(self.sb.helper("rollback", "--yes"))
        self.assertNotIn("\n\n", (self.sb.dir / "accession.record").read_text())

    # --------------------------------------------------------- round 5: one preamble (S3)

    def test_r5_update_with_the_catalog_volume_missing_changes_nothing(self) -> None:
        """P2-1: update with the catalog volume gone made an empty labelled one through the
        one-off backup container, said 'nothing was changed', and start then took it."""
        self.desktop()
        self.claimed_install_at("1.0.0-rc.0")
        vol = "accession_accession-data"
        self.ok(self.sb.helper("stop"))
        self.sb.set("containers", "")
        self.sb.set("volumes", "")
        err = self.fails(self.sb.helper("update"))
        self.assertIn(f"the catalog's Docker volume {vol} is missing", err)
        self.assertEqual(self.volumes(), [])
        self.assertFalse(self.sb.calls_of("docker compose run"))
        self.assertIn("1.0.0-rc.0", (self.sb.dir / "compose.yaml").read_text())
        self.assertIn("is missing", self.fails(self.sb.helper("start")))
        self.assertIn("is missing", self.fails(self.sb.helper("rollback", "--yes")))

    # ------------------------------------------------ round 5: engine and directory (S2)

    def test_r5_the_install_records_its_docker_engine_and_place(self) -> None:
        self.installed()
        r = self.record()
        self.assertEqual(r["engine"], ["ENGINE-0001"])
        self.assertEqual(r["home"], [str(self.sb.dir.resolve())])

    def test_r5_another_docker_engine_stops_every_change(self) -> None:
        self.installed()
        self.sb.set("engine_id", "ENGINE-0002")
        for cmd in (("start",), ("stop",), ("backup",), ("update",), ("uninstall", "--yes")):
            with self.subTest(cmd=cmd[0]):
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("another Docker engine", err)
                self.assertIn("accept-engine", err)
        st = self.ok(self.sb.helper("status"))
        self.assertIn("another Docker engine (ENGINE-0002)", st)
        self.assertEqual(self.record()["engine"], ["ENGINE-0001"])
        self.assertIn("needs a terminal", self.fails(self.sb.helper("accept-engine")))
        self.assertIn("did not match", self.fails(self.sb.helper("accept-engine", tty="yes\n")))
        out = self.ok(self.sb.helper("accept-engine", tty="accept\n"))
        self.assertIn("uses the Docker engine ENGINE-0002", out)
        self.ok(self.sb.helper("restart"))

    def test_r5_docker_info_without_an_answer_is_not_a_match(self) -> None:
        self.installed()
        self.sb.set("engine_id", "fail")
        err = self.fails(self.sb.helper("stop"))
        self.assertIn("Docker did not answer (docker info)", err)
        self.assertEqual(self.sb.calls_of("docker stop"), [])

    def test_r5_a_moved_install_says_so_and_is_recorded_once_its_container_is_gone(self) -> None:
        self.installed()
        new = self.sb.dir.parent / "accession-moved"
        self.sb.dir.rename(new)
        old = self.sb.dir
        self.sb.dir = new
        err = self.fails(self.sb.helper("start"))
        self.assertIn("was moved here from ~/accession", err)
        self.assertIn("docker rm -f accession && ~/accession-moved/accession start", err)
        self.assertIn("mv ~/accession-moved ~/accession", err)
        self.assertNotIn("other containers", err)
        st = self.sb.helper("status").stdout
        self.assertIn("moved here from ~/accession", st)
        self.sb.set("containers", "")  # the person removed the old container
        out = self.ok(self.sb.helper("start"))
        self.assertIn("its new place is recorded", out)
        self.assertEqual(self.record()["home"], [str(new.resolve())])
        self.ok(self.sb.helper("status"))

    def test_r5_a_copied_install_is_refused(self) -> None:
        self.installed()
        copy = self.sb.dir.parent / "accession-copy"
        shutil.copytree(self.sb.dir, copy, symlinks=True)
        self.sb.dir = copy
        err = self.fails(self.sb.helper("start"))
        self.assertIn("is a copy of the install in ~/accession", err)
        self.assertIn("--dir NEW_DIR --name NEW_NAME", err)
        self.assertIn("copy of the install", self.sb.helper("status").stdout)

    def test_r5_the_directory_is_compared_as_a_directory_not_as_a_string(self) -> None:
        """S2c: macOS ignores case; the container's working_dir spelt otherwise is still this
        install's own (the reviewer saw it reported as foreign)."""
        probe = self.sb.tmp / "CaseProbe"
        probe.mkdir()
        if not (self.sb.tmp / "caseprobe").exists():
            self.skipTest("this file system tells case apart")
        self.installed()
        cf = self.sb.state / "containers"
        spelt = str(self.sb.dir).replace("/accession", "/ACCESSION")
        cf.write_text(cf.read_text().replace(f"|{self.sb.dir}|", f"|{spelt}|"))
        out = self.ok(self.sb.helper("restart"))
        self.assertIn("restarted", out)

    # ----------------------------------------------- round 5: earlier installs (U1-U4)

    def test_r5_reading_commands_see_a_container_recreated_by_hand(self) -> None:
        """U4: status, logs and setup-link use the one candidate without writing it."""
        self.installed()
        cf = self.sb.state / "containers"
        cf.write_text(cf.read_text().replace("|cid0001|", "|cid0777|"))
        before = (self.sb.dir / "accession.record").read_text()
        st = self.ok(self.sb.helper("status"))
        self.assertIn("Container:           running", st)
        self.ok(self.sb.helper("logs"))
        self.assertEqual((self.sb.dir / "accession.record").read_text(), before)

    # ----------------------------------------------------- round 5: remaining findings

    def test_r5_delete_data_as_root_really_deletes(self) -> None:
        """`rm -rf --one-file-system -- /w/.` is refused by GNU rm: what the app's user wrote
        stayed behind. The stub's container now behaves like GNU rm as root."""
        self.installed()
        locked = self.sb.dir / "data" / "db" / "sub"
        locked.mkdir(parents=True)
        (locked / "f").write_text("x")
        (self.sb.dir / "data" / ".hidden").write_text("x")
        locked.chmod(0o555)
        try:
            out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        finally:
            unlock(locked)
        self.assertIn("Deleted: ", out)
        self.assertFalse((self.sb.dir / "data").exists())

    def test_r5_a_first_install_killed_part_way_is_installed_anew(self) -> None:
        self.kill_at("up")
        self.fails(self.sb.run("--yes"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        self.assertEqual(self.record()["state"], ["installing"])
        err = self.fails(self.sb.helper("start"))
        self.assertIn("did not finish", err)
        out = self.ok(self.sb.run("--yes"))
        self.assertIn("An install here did not finish", out)
        self.assertNotIn("Updating", out)
        self.assertEqual(self.record()["state"], ["installed"])
        self.assertEqual(len([c for c in self.container_ids() if c]), 1)

    def test_r5_a_failing_link_neither_fails_the_install_nor_hides_the_setup_link(self) -> None:
        binp = self.sb.home / ".local" / "bin"
        binp.mkdir(parents=True)
        binp.chmod(0o555)
        try:
            r = self.sb.run("--no-tailscale", tty="y\n", extra_env={"PATH": f"{self.sb.bin}:{binp}"})
        finally:
            unlock(binp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("could not add ~/.local/bin/accession", r.stderr)
        self.assertIn("ABCD-EFGH-0001", r.stdout)

    def test_r5_status_writes_nothing_to_the_app_without_the_lock(self) -> None:
        self.installed()
        rec = self.sb.dir / "accession.record"
        rec.write_text(rec.read_text() + "tailscale=on\n")
        self.sb.set("ts_mode", "running")
        self.sb.set("ts_serve", "https://box.tail1.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:8080\n\n")
        self.ok(self.sb.helper("status"))
        self.assertFalse((self.sb.state / "hosts").exists())
        self.assertNotIn("tailscale_url", rec.read_text())

    def test_r5_delete_data_compares_other_containers_mounts_as_directories(self) -> None:
        self.installed()
        link = self.sb.tmp / "another-spelling"
        link.symlink_to(self.sb.dir)
        spelt = str(link / "backups")  # the same directory, spelt otherwise (as Docker may report it)
        self.add_container(f"nas-sync|other|/srv/other|alpine|running|c-nas|bind::{spelt};")
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertIn("backups/ (another container uses it)", out)
        self.assertTrue((self.sb.dir / "backups").exists())

    def test_r5_a_mount_under_a_directory_with_a_space_is_seen(self) -> None:
        """mountinfo writes a space in a mount point as \\040: compared in that form."""
        d = self.sb.tmp / "my accession"
        self.ok(self.sb.run("--yes", "--dir", str(d)))
        (d / "backups" / "nas").mkdir()
        enc = os.path.realpath(d).replace(" ", "\\040")
        (self.sb.state / "mountinfo").write_text(f"36 35 0:31 / {enc}/backups/nas rw - nfs nas:/x rw\n")
        out = self.ok(self.sb.run("uninstall", "--delete-data", tty=f"uninstall\n{d}\n", script=d / "accession"))
        self.assertIn("backups/ (a mount point, or a mount is below it)", out)
        self.assertTrue((d / "backups" / "nas").exists())

    def test_r5_a_mount_beside_backups_with_a_newline_in_its_name_is_not_under_it(self) -> None:
        """A mount point "backups<newline>x" next to backups/ is not backups/ (decoding it into two
        lines made its first part look like backups/ itself)."""
        self.installed()
        (self.sb.state / "mountinfo").write_text(
            f"36 35 0:31 / {os.path.realpath(self.sb.dir)}/backups\\012x rw - nfs nas:/x rw\n")
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertNotIn("backups/ (a mount point", out)
        self.assertFalse((self.sb.dir / "backups").exists())

    def test_r5_a_mount_name_with_a_newline_is_decoded(self) -> None:
        self.installed()
        (self.sb.dir / "backups" / "a\nb").mkdir()
        (self.sb.state / "mountinfo").write_text(
            f"36 35 0:31 / {os.path.realpath(self.sb.dir)}/backups/a\\012b rw - nfs nas:/x rw\n")
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertIn("backups/ (a mount point, or a mount is below it)", out)
        self.assertTrue((self.sb.dir / "backups").exists())

    # ------------------------------------------------------ round 5: surviving mutations

    def test_r5_a_recorded_container_from_another_directory_is_never_stopped(self) -> None:
        """M1: own_ok's working-directory check."""
        self.installed()
        cf = self.sb.state / "containers"
        cf.write_text(cf.read_text().replace(f"|{self.sb.dir}|", "|/srv/elsewhere|"))
        err = self.fails(self.sb.helper("stop"))
        self.assertIn("other containers use this install", err)
        self.assertEqual(self.sb.calls_of("docker stop"), [])

    def test_r5_docker_that_lists_ids_but_inspects_nothing_changes_nothing(self) -> None:
        """M2: an empty answer from docker inspect while there are containers is no answer."""
        self.installed()
        self.sb.set("inspect_fails")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("could not list Docker's containers", err)
        self.assertEqual(self.sb.calls_of("docker restart"), [])

    def test_r5_a_failed_adoption_keeps_the_compose_labelled_volume(self) -> None:
        """M3: the fixture as Compose leaves it (labelled with the project): kept by undo_fresh."""
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("up_fails")
        self.fails(self.sb.run("--yes", "--use-existing-data"))
        self.assertEqual(self.volumes(), ["accession_accession-data"])

    def test_r5_an_adopted_volume_is_never_chowned(self) -> None:
        """M19: init_volume acts only on a volume this install made."""
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.ok(self.sb.run("--yes", "--use-existing-data"))
        self.assertFalse([c for c in self.sb.calls() if c.startswith("docker run --rm --user 0 --entrypoint sh -v accession_accession-data:/data")])

    def test_r5_uninstall_leaves_a_volume_labelled_for_another_project(self) -> None:
        """M4."""
        self.desktop()
        self.installed()
        self.sb.set("volumes", "accession_accession-data|someone-else\n")
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertIn("Left alone: the Docker volume accession_accession-data", out)
        self.assertEqual(self.volumes(), ["accession_accession-data"])

    def test_r5_a_mount_that_appears_after_the_question_is_still_respected(self) -> None:
        """M23: deletable is asked again right before each delete."""
        self.installed()
        mi = self.sb.state / "mountinfo"
        self.sb.set("hook_rm", f"printf '36 35 0:31 / {os.path.realpath(self.sb.dir)}/backups/nas rw - nfs nas:/x rw\\n' >{shlex.quote(str(mi))}\n")
        (self.sb.dir / "backups" / "nas").mkdir()
        out = self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertTrue((self.sb.dir / "backups").exists(), out)


    # ------------------------------------------- S5: the app's catalog lock (exit status 75)

    def test_r5_a_rollback_whose_restore_finds_the_catalog_in_use_keeps_the_marker(self) -> None:
        self.updated(restore_in_use="")
        err = self.fails(self.sb.helper("rollback", "--yes"))
        t = self
        t.assertIn("another Accession server or a restore is using the catalog in /data", err)  # the app's own words
        t.assertIn("nothing was restored", err)
        t.assertNotIn("part-restored", err)
        t.assertIn("rollback --finish", err)
        t.assertIn("rollback --undo", err)
        r = self.record()
        t.assertEqual((r.get("op"), r.get("op_step")), (["rollback"], ["restore"]))
        t.assertIsNone(r.get("op_restored"), "the refused restore touched nothing")
        (self.sb.state / "restore_in_use").unlink()
        out = self.ok(self.sb.helper("rollback", "--finish"))
        t.assertIn("Accession 1.0.0-rc.0 is back", out)
        t.assertNotIn("op", self.record())

    def test_r5_a_restore_refused_by_the_catalog_lock_is_undone_without_a_second_restore(self) -> None:
        self.updated(restore_in_use="")
        self.fails(self.sb.helper("restore", self.PRE1, "--yes"))
        self.assertEqual(self.record().get("op"), ["restore"])
        (self.sb.state / "restore_in_use").unlink()
        runs = len(self.restore_runs())
        out = self.ok(self.sb.helper("restore", "--undo"))
        self.assertIn("never touched it", out)
        self.assertEqual(len(self.restore_runs()), runs, "nothing restored, so nothing to restore back")
        self.assertNotIn("op", self.record())

    def test_r5_an_app_refused_by_the_catalog_lock_says_so_and_does_not_wait_out_the_timeout(self) -> None:
        self.claimed_install_at(VERSION)
        self.sb.set("app_in_use")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("another Accession server or a restore is using this install's catalog", err)
        self.assertIn("Accession did not start: another Accession server", err)  # the app's line
        self.assertNotIn("did not become ready within", err)

    def test_r5_an_update_whose_new_version_finds_the_catalog_in_use_keeps_the_marker(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.sb.set("app_in_use")
        err = self.fails(self.sb.helper("update"))
        self.assertIn("another Accession server or a restore is using this install's catalog", err)
        self.assertIn("update --finish", err)
        self.assertEqual((self.record().get("op"), self.record().get("op_step")), (["update"], ["start"]))

    # ================================================ round 6: restore on the app's contract (Cut 2)

    def restores(self) -> list[str]:
        """The guarded restores run (one-off containers, in the foreground), as called."""
        return [c for c in self.sb.calls() if c.startswith("docker compose run --rm --no-deps accession accession-admin restore /")
                and "--verify-only" not in c]

    def safety_copies(self) -> list[str]:
        return [ln for ln in (self.sb.state / "kept_ops").read_text().splitlines() if ln.startswith(("pre-rollback|", "pre-restore|"))] \
            if (self.sb.state / "kept_ops").exists() else []

    def journal(self) -> list[str]:
        p = self.sb.state / "journal"
        return p.read_text().strip().split("|") if p.exists() else ["none", "", ""]

    def test_r6_the_restore_runs_in_the_foreground_with_the_operations_token(self) -> None:
        before = self.rolled_forward()
        out = self.ok(self.sb.helper("rollback", tty="rollback\n"))
        runs = self.restores()
        self.assertEqual(len(runs), 1, runs)
        tok = self.journal()[1]
        self.assertTrue(tok)
        self.assertTrue(runs[0].endswith(f"restore /backups/{self.PRE1} --no-migrate --force --op {tok} --json"), runs)
        self.assertIn(f"docker compose run --rm --no-deps accession accession-admin backup --keep pre-rollback --op {tok} --json", self.sb.calls())
        self.assertEqual(self.journal()[0], "completed")
        self.assertIn("Accession 1.0.0-rc.0 is back", out)
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), before)
        self.assertFalse([c for c in self.sb.calls() if " run -d " in c or "io.accession.op" in c])

    def test_r6_the_archives_own_warnings_are_said_and_are_not_a_failure(self) -> None:
        self.rolled_forward()
        self.sb.set("restore_warnings", "images/2024/ab.jpg is missing from the archive\n")
        out = self.ok(self.sb.helper("rollback", tty="rollback\n"))
        self.assertIn("declared these problems in the archive itself", out)
        self.assertIn("images/2024/ab.jpg is missing from the archive", out)
        self.assertNotIn("op", self.record())

    def test_r6_a_restore_refused_before_it_touched_anything_puts_everything_back(self) -> None:
        """76: refused, nothing touched. This pass's swap is put back and the marker goes; the
        safety copy made on the way stays listed."""
        current = self.rolled_forward() and (self.sb.dir / "compose.yaml").read_text()
        self.sb.set("restore_refuses")
        res = self.sb.helper("rollback", tty="rollback\n")
        err = self.fails(res)
        self.assertIn("nothing was restored and nothing was changed", err)
        self.assertIn("never touched the catalog", err)
        self.assertIn(f"Accession {VERSION} is running again", err)
        self.assertIn("The safety copy made first was not needed", err)
        self.assertEqual((self.sb.state / "status").read_text().strip(), "running")
        self.assertNotIn("op", self.record())
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), current)
        self.assertIn(self.SAFETY2, " ".join(self.record()["kept"]))
        self.assertEqual(self.journal()[0], "none")

    def test_r6_a_restore_in_use_keeps_the_marker_and_says_wait(self) -> None:
        self.rolled_forward()
        self.sb.set("restore_in_use")
        err = self.fails(self.sb.helper("rollback", tty="rollback\n"))
        self.assertIn("using this install's catalog", err)
        self.assertIn("wait for it to end, or stop it", err)
        self.assertEqual(self.record()["op_step"], ["restore"])
        self.assertIn("rollback --finish", err)

    def test_r6_a_part_restore_keeps_the_marker_and_the_server_stays_down(self) -> None:
        for flag in ("restore_fails", "restore_dies"):
            with self.subTest(flag=flag):
                self.tearDown()
                self.setUp()
                self.rolled_forward()
                self.sb.set(flag)
                err = self.fails(self.sb.helper("rollback", tty="rollback\n"))
                self.assertIn("part-restored", err)
                self.assertIn("rollback --finish", err)
                self.assertIn("rollback --undo", err)
                self.assertEqual(self.record()["op_step"], ["restore"])
                self.assertEqual(self.journal()[0], "started")
                self.assertIn("rollback --finish", self.fails(self.sb.helper("start")))
                st = self.sb.helper("status").stdout
                self.assertNotIn("Start it with", st)
                (self.sb.state / flag).unlink(missing_ok=True)
                out = self.ok(self.sb.helper("rollback", "--finish"))
                self.assertIn("Accession 1.0.0-rc.0 is back", out)
                self.assertEqual(len(self.safety_copies()), 1, self.safety_copies())
                self.assertEqual(self.journal()[0], "completed")

    def test_r6_what_the_restore_did_is_asked_never_guessed(self) -> None:
        """An exit status the contract does not name: the journal says what happened."""
        self.rolled_forward()
        self.sb.set("restore_dies")
        self.sb.set("status_fails")
        err = self.fails(self.sb.helper("rollback", tty="rollback\n"))
        self.assertIn("what it did cannot be told", err)
        self.assertEqual(self.record()["op_step"], ["restore"])

    def test_r6_killed_at_each_step_the_operation_finishes_with_one_safety_copy(self) -> None:
        """The helper killed (KILL) at each step: status says where; start is refused; --finish
        ends started, with exactly one safety copy for the operation."""
        for when, step in (("stop", "stop"), ("backup", "safety"), ("backup_done", "safety"), ("restore", "restore"),
                           ("restore_done", "restore"), ("up", "start")):
            with self.subTest(when=when):
                self.tearDown()
                self.setUp()
                self.rollback_killed_at(when)
                self.assertEqual(self.record()["op_step"], [step])
                self.assertIn("rollback --finish", self.sb.helper("status").stdout)
                self.assertIn("rollback --finish", self.fails(self.sb.helper("start")))
                out = self.ok(self.sb.helper("rollback", "--finish"))
                self.assertIn("Accession 1.0.0-rc.0 is back", out)
                self.assertEqual(len(self.safety_copies()), 1, self.safety_copies())
                self.assertEqual(self.record()["return_backup"], [self.SAFETY2])
                self.assertEqual(len(set(self.sb.state.joinpath("restored").read_text().split())), 1)
                tokens = {m.group(1) for c in self.sb.calls() if "accession-admin restore /" in c or "backup --keep" in c
                          for m in [re.search(r"--op (\S+)", c)] if m}
                self.assertEqual(len(tokens), 1, tokens)  # every pass, one operation token

    def test_r6_killed_at_each_step_the_operation_undoes(self) -> None:
        for when, step in (("stop", "stop"), ("backup_done", "safety"), ("restore", "restore"), ("restore_done", "restore"), ("up", "start")):
            with self.subTest(when=when):
                self.tearDown()
                self.setUp()
                self.rolled_forward()
                current = (self.sb.dir / "compose.yaml").read_text()
                self.kill_at(when)
                self.fails(self.sb.helper("rollback", "--yes"))
                shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
                out = self.ok(self.sb.helper("rollback", "--undo"))
                self.assertIn("was undone", out)
                self.assertNotIn("op", self.record())
                self.assertEqual((self.sb.dir / "compose.yaml").read_text(), current)
                self.assertLessEqual(len(self.safety_copies()), 1 if when in ("stop",) else 2, self.safety_copies())

    def test_r6_the_safety_copy_is_recorded_on_a_later_pass_too(self) -> None:
        """Killed after the app kept the safety copy, before the record named it: --finish asks
        again with the same token and the app returns the same archive."""
        self.rollback_killed_at("backup_done")
        self.assertNotIn("op_safety", self.record())
        self.ok(self.sb.helper("rollback", "--finish"))
        self.assertEqual(self.backups_made(), 2)  # the update's and one safety copy
        self.assertEqual(self.record()["return_backup"], [self.SAFETY2])

    def test_r6_a_later_pass_after_the_restore_completed_never_says_nothing_was_restored(self) -> None:
        self.rollback_killed_at("restore_done")
        self.sb.set("restore_refuses")  # whatever this pass's run says, the journal decides
        out = self.ok(self.sb.helper("rollback", "--finish"))
        self.assertIn("Accession 1.0.0-rc.0 is back", out)
        self.assertNotIn("nothing was restored", out)

    def test_r6_a_restore_that_completed_and_died_before_saying_so_is_done(self) -> None:
        """Exit 137 after the journal says completed for this token: done, never "nothing restored"."""
        self.rolled_forward()
        self.sb.set("restore_dies_after")
        out = self.ok(self.sb.helper("rollback", "--yes"))
        self.assertIn("Accession 1.0.0-rc.0 is back", out)
        self.assertNotIn("nothing was restored", out)
        self.assertNotIn("op", self.record())

    def test_r6_a_signal_before_the_restore_on_a_later_pass_keeps_the_marker(self) -> None:
        self.needs_ps()
        self.rollback_killed_at("restore_done")
        swapped = (self.sb.dir / "compose.yaml").read_text()
        for when in ("stop",):  # (the safety copy was made on the first pass: no backup now)
            with self.subTest(when=when):
                self.sb.set(f"interrupt_{when}")
                res = self.sb.helper("rollback", "--finish")
                self.assertEqual(res.returncode, 130, res.stdout + res.stderr)
                self.assertEqual(self.record()["op"], ["rollback"])
                self.assertEqual((self.sb.dir / "compose.yaml").read_text(), swapped)
                self.assertIn("rollback --finish", res.stderr)
                (self.sb.state / f"interrupt_{when}").unlink(missing_ok=True)

    def test_r6_the_safety_copy_is_made_by_the_version_whose_catalog_it_is(self) -> None:
        self.rolled_forward()
        self.ok(self.sb.helper("rollback", tty="rollback\n"))
        runs = [ln for ln in (self.sb.state / "runs_by").read_text().splitlines() if "backup --keep pre-rollback" in ln]
        self.assertTrue(runs and runs[0].startswith(IMAGE + " "), runs)

    def test_r6_undo_checks_the_safety_copy_before_anything(self) -> None:
        self.rolled_forward()
        self.sb.set("restore_fails")
        self.fails(self.sb.helper("rollback", tty="rollback\n"))
        (self.sb.state / "restore_fails").unlink(missing_ok=True)
        rec = (self.sb.dir / "accession.record").read_text()
        self.sb.set("verify_fails")
        err = self.fails(self.sb.helper("rollback", "--undo"))
        self.assertIn("does not check out", err)
        self.assertEqual((self.sb.dir / "accession.record").read_text(), rec)

    def test_r6_undo_of_a_part_restore_restores_the_safety_copy_with_the_first_version(self) -> None:
        current = self.rolled_forward() and (self.sb.dir / "compose.yaml").read_text()
        self.sb.set("restore_fails")
        self.fails(self.sb.helper("rollback", tty="rollback\n"))
        tok = self.journal()[1]
        (self.sb.state / "restore_fails").unlink(missing_ok=True)
        out = self.ok(self.sb.helper("rollback", "--undo"))
        self.assertIn("The rollback was undone", out)
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), current)
        j = self.journal()
        self.assertEqual((j[0], j[2]), ("completed", f"/backups/{self.SAFETY2}"))
        self.assertNotEqual(j[1], tok)
        # The part-restored catalog is not "kept": no second safety copy.
        self.assertEqual(len(self.safety_copies()), 1, self.safety_copies())
        self.assertNotIn("op", self.record())
        runs = [ln for ln in (self.sb.state / "runs_by").read_text().splitlines() if f"restore /backups/{self.SAFETY2} --force" in ln]
        self.assertTrue(runs and runs[-1].startswith(IMAGE + " "), runs)

    def test_r6_undo_of_a_whole_restore_keeps_that_catalog_first(self) -> None:
        self.rollback_killed_at("up")
        self.ok(self.sb.helper("rollback", "--undo"))
        self.assertEqual(len(self.safety_copies()), 2, self.safety_copies())

    def test_r6_undo_that_never_touched_the_catalog_only_puts_back(self) -> None:
        current = self.rolled_forward() and (self.sb.dir / "compose.yaml").read_text()
        self.kill_at("backup_done")
        self.fails(self.sb.helper("rollback", "--yes"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        out = self.ok(self.sb.helper("rollback", "--undo"))
        self.assertIn("never touched it", out)
        self.assertEqual(self.restores(), [])
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), current)

    def test_r6_update_undo_at_start_is_a_rollback_with_its_own_token(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.kill_at("up")
        self.fails(self.sb.helper("update"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        self.assertEqual(self.record()["op"], ["update"])
        out = self.ok(self.sb.helper("update", "--undo"))
        self.assertIn("Accession 1.0.0-rc.0 is back", out)
        self.assertEqual(self.journal()[0], "completed")

    def test_r6_restore_by_name_on_the_contract(self) -> None:
        self.updated()
        self.ok(self.sb.helper("backup"))
        name = "accession-backup-20260102T000000Z-0000abc2.zip"
        out = self.ok(self.sb.helper("restore", name, tty="restore\n"))
        self.assertIn(f"with the catalog from {name}", out)
        tok = self.journal()[1]
        self.assertIn(f"docker compose run --rm --no-deps accession accession-admin backup --keep pre-restore --op {tok} --json", self.sb.calls())
        self.assertNotIn("op", self.record())

    def test_r6_an_unfinished_install_with_data_left_is_refused(self) -> None:
        self.kill_at("up_start")
        self.fails(self.sb.run("--yes"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        (self.sb.dir / "data" / "catalog.sqlite3").write_text("x")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("left files in", err)
        self.assertTrue((self.sb.dir / "data" / "catalog.sqlite3").exists())
        self.assertEqual(self.record()["state"], ["installing"])

    def test_r6_need_volume_checks_the_label(self) -> None:
        self.desktop()
        self.installed()
        self.sb.set("volumes", "accession_accession-data|someone-else\n")
        before = len(self.sb.calls())
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("is not this install's", err)
        self.assertFalse([c for c in self.sb.calls()[before:] if c.startswith("docker compose up")])

    def test_r6_part_restored_catalog_start_says_so_at_once(self) -> None:
        self.installed()
        self.ok(self.sb.helper("stop"))
        self.sb.set("journal", "started|someop|/backups/x.zip")
        before = len(self.sb.calls())
        err = self.fails(self.sb.helper("start"))
        # Asked before anything starts (round 8): the app's journal, never a wait for readiness.
        self.assertIn("the catalog is part-restored (a restore of /backups/x.zip, op someop did not finish)", err)
        self.assertIn("restore NAME", err)
        self.assertNotIn("did not become ready", err)
        self.assertFalse([c for c in self.sb.calls()[before:] if " up -d" in c or c.endswith(" up")])

    # ------------------------------------------------- round 7: a journal that says started wins
    def part_restored(self) -> str:
        """An install whose catalog a restore run by hand left part-restored (no marker here):
        the app exits 77 again and again. Returns a backup's name in backups/."""
        self.installed()
        self.ok(self.sb.helper("backup"))
        self.sb.set("journal", "started|byhand|/backups/other.zip")
        return "accession-backup-20260101T000000Z-0000abc1.zip"

    def test_r7_restore_by_name_mends_a_catalog_a_restore_by_hand_left_part_restored(self) -> None:
        name = self.part_restored()
        before = len(self.sb.calls())
        out = self.ok(self.sb.helper("restore", name, "--yes"))
        calls = self.sb.calls()[before:]
        self.assertFalse([c for c in calls if c.startswith("docker compose exec")], calls)
        self.assertIn("already part-restored", out)
        self.assertEqual(self.journal()[0], "completed")
        self.assertNotIn("op", self.record())
        self.assertEqual((self.sb.state / "status").read_text().strip(), "running")

    def test_r7_undo_keeps_the_marker_while_the_journal_says_started(self) -> None:
        for op in ("someone-else", ""):  # another op's restore; an unreadable journal (no op)
            with self.subTest(op=op):
                self.tearDown()
                self.setUp()
                self.rollback_killed_at("stop")
                self.sb.set("journal", f"started|{op}|/backups/other.zip")
                before = len(self.sb.calls())
                err = self.fails(self.sb.helper("rollback", "--undo"))
                self.assertIn("part-restored", err)
                self.assertEqual(self.record()["op"], ["rollback"])
                self.assertFalse([c for c in self.sb.calls()[before:] if c.startswith("docker compose up")])
                out = self.ok(self.sb.helper("rollback", "--finish"))
                self.assertIn("already part-restored", out)
                self.assertEqual(self.journal()[0], "completed")
                self.assertNotIn("op", self.record())

    def test_r7_an_undo_of_an_undo_cut_off_never_takes_the_first_restore_for_never_touched(self) -> None:
        """rollback part-restores (token A); its --undo (token B) is killed at stop; restore --undo
        then sees A, not B, in a started journal: still part-restored, the marker stays."""
        self.updated()
        self.sb.set("restore_dies")
        self.fails(self.sb.helper("rollback", "--yes"))
        (self.sb.state / "restore_dies").unlink()
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        self.assertEqual(self.journal()[0], "started")
        self.kill_at("stop")
        self.fails(self.sb.helper("rollback", "--undo"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        self.assertEqual(self.record()["op"], ["restore"])
        err = self.fails(self.sb.helper("restore", "--undo"))
        self.assertIn("part-restored", err)
        self.assertEqual(self.record()["op"], ["restore"])
        self.ok(self.sb.helper("restore", "--finish"))
        self.assertEqual(self.journal()[0], "completed")
        self.assertNotIn("op", self.record())

    def test_r7_status_and_doctor_name_the_way_out_of_a_part_restored_catalog(self) -> None:
        name = self.part_restored()
        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                if stopped:
                    self.ok(self.sb.helper("stop"))
                out = self.sb.helper("status").stdout
                self.assertIn("part-restored", out)
                self.assertIn("accession restore NAME", out)
                self.assertIn(name, out)
                self.assertNotIn("Start it with", out)
                doc = self.sb.helper("doctor").stdout
                self.assertIn("part-restored", doc)
                self.assertNotIn("accession start)", doc)

    def test_r7_a_start_that_finds_the_catalog_part_restored_stops_the_container(self) -> None:
        self.installed()
        self.ok(self.sb.helper("stop"))
        self.sb.set("journal", "started|byhand|/backups/x.zip")
        for cmd in ("start", "restart"):
            with self.subTest(cmd=cmd):
                err = self.fails(self.sb.helper(cmd))
                self.assertNotEqual((self.sb.state / "status").read_text().strip(), "running")
                self.assertIn("accession restore NAME", err)
                self.assertNotIn("--finish", err)

    def test_r7_a_check_while_the_app_cannot_start_never_says_it_keeps_running(self) -> None:
        name = self.part_restored()
        self.sb.set("verify_fails")
        before = len(self.sb.calls())
        err = self.fails(self.sb.helper("restore", name, "--yes"))
        self.assertIn("checksum mismatch", err)
        self.assertNotIn("keeps running", err)
        self.assertFalse([c for c in self.sb.calls()[before:] if c.startswith("docker compose exec")])

    def test_r7_a_safety_copy_that_finds_the_disk_full_changes_nothing(self) -> None:
        self.updated()
        self.sb.set("backup_disk_full")
        err = self.fails(self.sb.helper("rollback", "--yes"))
        self.assertIn("nothing was changed", err)
        self.assertIn("about 50 MB", err)
        self.assertNotIn("op", self.record())
        self.assertEqual((self.sb.state / "status").read_text().strip(), "running")
        self.assertNotIn("rollback --finish", err)

    def test_r7_a_helper_whose_compose_file_is_gone_never_acts_on_another_install(self) -> None:
        self.ok(self.sb.run("--yes"))
        lab = self.sb.tmp / "lab" / "accession"
        self.ok(self.sb.run("--yes", "--dir", str(lab), "--name", "accession-lab", "--port", "18100", "--https-port", "18101"))
        (lab / "compose.yaml").unlink()
        for args in (("stop",), ("start",), ("restart",), ("update",), ("rollback", "--yes"), ("backup",), ("status",)):
            with self.subTest(args=args):
                before = len(self.sb.calls())
                res = self.sb.run(*args, script=lab / "accession")
                self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("compose.yaml is missing", res.stderr)
                self.assertIn("compose.yaml", res.stderr.split("compose.yaml is missing", 1)[1])
                calls = self.sb.calls()[before:]
                self.assertFalse([c for c in calls if c.startswith(("docker stop", "docker compose", "docker restart"))], calls)
        self.assertEqual((self.sb.state / "status").read_text().strip(), "running")

    def test_r7_docker_silent_as_a_fresh_install_begins_leaves_nothing_the_next_run_cannot_clear(self) -> None:
        self.sb.set("engine_id", "fail")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("Docker did not answer", err)
        (self.sb.state / "engine_id").unlink()
        self.ok(self.sb.run("--yes"))
        self.assertEqual(self.record()["state"], ["installed"])

    def test_r7_an_unfinished_install_recorded_without_its_engine_is_cleared(self) -> None:
        """A record an earlier run left with state=installing and no engine (written before it)."""
        d = self.sb.home / "accession"
        d.mkdir()
        (d / "accession.record").write_text("# accession install record\nformat=1\nproject=accession\nstate=installing\n")
        (d / "accession.record").chmod(0o600)
        self.ok(self.sb.run("--yes"))
        self.assertEqual(self.record()["state"], ["installed"])

    def test_r7_a_rollback_to_a_version_without_the_restore_contract_is_refused_before_the_stop(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        old = re.search(r"image:\s*(\S+)", (self.sb.dir / "compose.yaml").read_text()).group(1)
        self.ok(self.sb.helper("update"))
        self.sb.set("old_app_images", old + "\n")
        before = len(self.sb.calls())
        err = self.fails(self.sb.helper("rollback", "--yes"))
        self.assertIn("restore steps", err)
        calls = self.sb.calls()[before:]
        self.assertFalse([c for c in calls if c.startswith("docker stop")], calls)
        self.assertNotIn("op", self.record())
        self.assertEqual((self.sb.state / "status").read_text().strip(), "running")

    def test_r7_an_update_to_a_version_without_the_restore_contract_is_refused(self) -> None:
        self.installed()
        old = IMAGE.split("@")[0].rsplit(":", 1)[0] + ":9.9.9"
        self.sb.set_release_image(old)
        self.sb.set("old_app_images", old + "\n")
        compose = (self.sb.dir / "compose.yaml").read_text()
        err = self.fails(self.sb.helper("update"))
        self.assertIn("restore steps", err)
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), compose)
        self.assertNotIn("op", self.record())

    def test_r7_a_copied_install_points_at_the_installer_and_status_agrees(self) -> None:
        self.installed()
        copy = self.sb.dir.parent / "accession-copy"
        shutil.copytree(self.sb.dir, copy, symlinks=True)
        self.sb.dir = copy
        err = self.fails(self.sb.helper("start"))
        fix = err.split("For a second install", 1)[1]
        self.assertIn("install.sh | sh -s -- --dir NEW_DIR --name NEW_NAME", fix)
        self.assertNotIn("accession update", fix)
        st = self.sb.helper("status").stdout
        self.assertIn("copy of the install", st)
        self.assertNotIn("Start it with", st)

    def test_r7_a_moved_install_status_names_the_container_start_names(self) -> None:
        self.installed()
        new = self.sb.dir.parent / "accession-moved"
        self.sb.dir.rename(new)
        self.sb.dir = new
        err = self.fails(self.sb.helper("start"))
        self.assertIn("its container accession (running) was made there", err)
        st = self.sb.helper("status").stdout
        self.assertNotIn("Container:           missing", st)
        self.assertIn("accession (running), made in ~/accession: ~/accession-moved/accession start says what to do", st)
        self.assertNotIn("Start it with", st)

    def test_r7_composes_leftover_of_an_interrupted_recreate_is_removed_not_a_conflict(self) -> None:
        """Compose makes the new container first, as <12 hex>_NAME (created); cut off, it stays.
        Proven Compose's and never started, the next command that changes the install removes it."""
        self.installed()
        self.leftover(self.record()["container_id"][0][:12])
        out = self.ok(self.sb.helper("restart"))
        self.assertIn("docker rm cleft", self.sb.calls())
        self.assertIn("never started", out)
        self.assertNotIn("cleft", (self.sb.state / "containers").read_text())

    def test_r7_a_container_named_like_composes_leftover_that_ran_is_still_a_conflict(self) -> None:
        self.installed()
        self.leftover(self.record()["container_id"][0][:12], state="exited")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("other containers use this install", err)
        self.assertNotIn("docker rm cleft", self.sb.calls())

    def fake_free_kb(self, kb: int) -> None:
        """`df -Pk` reports KB free on every file system."""
        (self.sb.bin / "df").unlink(missing_ok=True)
        self.sb._stub("df", "#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
                            f"echo '/dev/x 100000 90000 {kb} 90% /'\n")

    def test_r7_a_missing_backups_directory_says_what_happened_and_what_to_do(self) -> None:
        self.updated()
        shutil.rmtree(self.sb.dir / "backups")
        err = self.fails(self.sb.helper("start"))
        self.assertIn("backups/ is missing", err)
        self.assertIn("mount it", err)
        self.assertIn("mkdir ~/accession/backups", err)
        self.assertIn("kept backups", err)
        err = self.fails(self.sb.helper("backup"))
        self.assertIn("backups/ is missing", err)
        self.assertNotIn("Errno", err)
        st = self.sb.helper("status").stdout
        kept = "accession-backup-20260101T000000Z-0000abc1-kept-pre-update.zip"
        self.assertIn(f"{kept} (not in backups/ any more)", st)
        self.assertNotIn(f"remove: rm ~/accession/backups/{kept}", st)
        res = self.sb.helper("doctor")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("backups/ is missing", res.stdout)

    def test_r7_a_missing_data_directory_says_the_catalog_folder_is_gone(self) -> None:
        self.installed()
        shutil.rmtree(self.sb.dir / "data")
        err = self.fails(self.sb.helper("start"))
        self.assertIn("data/ is missing", err)
        self.assertIn("catalog", err)
        self.assertIn("move it back", err)
        self.assertIn("restore", err)
        self.assertIn("mkdir -m 700 ~/accession/data", err)
        res = self.sb.helper("doctor")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("data/ is missing", res.stdout)

    def test_r7_status_and_doctor_weigh_the_kept_backups_against_the_free_space(self) -> None:
        self.updated()
        st = self.sb.helper("status").stdout
        self.assertIn("Kept backups take:", st)
        self.fake_free_kb(1)
        st = self.sb.helper("status").stdout
        self.assertIn("more than the space left", st)
        doc = self.sb.helper("doctor").stdout
        self.assertIn("kept backups take", doc)
        self.assertIn("more than the space left", doc)

    def test_r7_a_refused_restore_after_an_earlier_completed_one_is_never_taken_for_done(self) -> None:
        """The journal says completed, but for another operation's token: this one restored nothing."""
        self.updated()
        self.sb.set("journal", "completed|an-earlier-op|/backups/earlier.zip")
        self.sb.set("restore_refuses")
        err = self.fails(self.sb.helper("rollback", "--yes"))
        self.assertIn("nothing was restored", err)
        self.assertNotIn("is back", err)
        self.assertNotIn("op", self.record())

    def test_r7_a_garbled_journal_answer_is_no_answer(self) -> None:
        self.rollback_killed_at("restore")
        self.sb.set("status_garbled")
        err = self.fails(self.sb.helper("rollback", "--undo"))
        self.assertIn("answer about its restore journal could not be read", err)
        self.assertIn("until it can tell whether a restore of the catalog was cut off", err)
        self.assertEqual(self.record()["op"], ["rollback"])

    def test_r7_delete_data_never_deletes_where_the_mounts_cannot_be_listed(self) -> None:
        self.ok(self.sb.run("--yes"))
        self.sb.set("mount_fails")
        (self.sb.dir / "backups" / "a.zip").write_text("x")
        res = self.sb.helper(
            "uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n",
            extra_env={"ACCESSION_MOUNTINFO": str(self.sb.tmp / "none")},
        )
        self.ok(res)
        self.assertTrue((self.sb.dir / "backups" / "a.zip").exists(), res.stdout + res.stderr)

    def test_r7_docker_silent_about_the_container_never_counts_it_as_gone_or_another(self) -> None:
        self.installed()
        for cmd in (("stop",), ("uninstall", "--yes"), ("restart",)):
            with self.subTest(cmd=cmd[0]):
                self.sb.set("inspect_silent")
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("Docker did not answer about Accession's container", err)
                self.assertNotIn("other containers", err)
                (self.sb.state / "inspect_silent").unlink()
                self.assertIn("|running|", (self.sb.state / "containers").read_text())
                self.assertTrue((self.sb.dir / "accession.record").exists())

    def test_r7_accept_engine_in_a_moved_install_records_no_engine(self) -> None:
        self.installed()
        new = self.sb.dir.parent / "accession-moved"
        self.sb.dir.rename(new)
        self.sb.dir = new
        self.sb.set("engine_id", "ENGINE-0002")
        err = self.fails(self.sb.helper("accept-engine", tty="accept\n"))
        self.assertIn("was moved here", err)
        self.assertEqual(self.record()["engine"], ["ENGINE-0001"])

    def test_r7_a_port_taken_during_an_update_points_at_its_finish(self) -> None:
        """The app held its ports when the update began (no check then); another program took one
        while it was stopped. The advice must be one the unfinished-update guard then accepts."""
        self.claimed_install_at("1.0.0-rc.0")
        self.sb.set("busy_ports", "8080")
        err = self.fails(self.sb.helper("update"))
        self.assertIn("port 8080 is already in use", err)
        self.assertIn("update --finish", err)
        self.assertNotIn("--port", err)
        (self.sb.state / "busy_ports").unlink()
        self.ok(self.sb.helper("update", "--finish"))

    def test_r7_an_undo_after_the_safety_copy_was_kept_unrecorded_lists_it(self) -> None:
        """Killed after the app kept the safety copy, before the record named it; then --undo:
        the archive the app kept for this operation's token is listed, never left unnamed."""
        self.rollback_killed_at("backup_done")
        self.assertNotIn("op_safety", self.record())
        self.ok(self.sb.helper("rollback", "--undo"))
        listed = " ".join(self.record()["kept"])
        names = [ln.split("|")[-1] for ln in self.safety_copies()]
        self.assertTrue(names)
        st = self.sb.helper("status").stdout
        for name in names:
            self.assertIn(name, listed)
            self.assertIn(name, st)

    def test_r7_a_check_that_does_not_say_schema_known_is_not_taken_as_known(self) -> None:
        self.rolled_forward()
        self.sb.set("verify_no_schema")
        err = self.fails(self.sb.helper("rollback", "--yes"))
        self.assertIn("did not say whether it can open it", err)
        self.assertNotIn("op", self.record())
        self.assertEqual(self.sb.state.joinpath("status").read_text().strip(), "running")

    def test_r7_a_restore_completed_by_the_journal_still_shows_its_warnings(self) -> None:
        self.rolled_forward()
        self.sb.set("restore_dies_after")
        self.sb.set("restore_warnings", "images/2024/ab.jpg is missing from the archive\n")
        out = self.ok(self.sb.helper("rollback", "--yes"))
        self.assertIn("Accession 1.0.0-rc.0 is back", out)
        self.assertIn("images/2024/ab.jpg is missing from the archive", out)

    def test_r7_journal_strings_are_unescaped(self) -> None:
        self.part_restored()
        self.sb.set("journal", 'started|byhand|/backups/it"s.zip')
        st = self.sb.helper("status").stdout
        self.assertIn('/backups/it"s.zip', st)
        self.assertNotIn('it\\"s', st)

    def test_r7_a_lock_without_an_owner_is_never_taken_over(self) -> None:
        self.installed()
        lock = self.sb.dir / ".accession.lock"
        lock.mkdir()
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("names no owner", err)
        self.assertIn("rm -rf ~/accession/.accession.lock", err)
        self.assertTrue(lock.is_dir())

    def test_r7_uninstall_removes_a_link_whose_path_has_a_space(self) -> None:
        self.installed()
        d = self.sb.home / "my bin"
        d.mkdir()
        (d / "accession").symlink_to(self.sb.dir / "accession")
        with (self.sb.dir / "accession.record").open("a") as f:
            f.write(f"link={d}/accession\n")
        self.ok(self.sb.helper("uninstall", "--yes"))
        self.assertFalse((d / "accession").is_symlink())

    def test_r7_delete_data_keeps_rm_on_one_file_system_where_rm_can(self) -> None:
        self.ok(self.sb.run("--yes"))
        real = shutil.which("rm", path=REAL_PATH) or "/bin/rm"
        (self.sb.bin / "rm").unlink(missing_ok=True)
        self.sb._stub("rm", "#!/bin/sh\n"
                      'if [ "$1" = --help ]; then echo "  --one-file-system  stay on one file system"; exit 0; fi\n'
                      'echo "$*" >>"$STUB_STATE/rm_calls"\n'
                      'a=""; for x in "$@"; do [ "$x" = --one-file-system ] || a="$a \"$x\""; done\n'
                      f'eval "exec {real} $a"\n')
        res = self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n")
        self.ok(res)
        calls = (self.sb.state / "rm_calls").read_text()
        self.assertIn("-rf --one-file-system -- ", calls)

    def test_r7_env_lines_with_export_or_spaces_are_read_and_replaced(self) -> None:
        self.installed()
        env = self.sb.dir / ".env"
        text = env.read_text()
        import re
        text = re.sub(r"^PUID=.*$", "export PUID=1234", text, flags=re.M)
        text = re.sub(r"^ACCESSION_HTTP_PORT=.*$", "  ACCESSION_HTTP_PORT=8095", text, flags=re.M)
        env.write_text(text)
        self.ok(self.sb.run("--yes"))
        lines = env.read_text().splitlines()
        self.assertEqual([ln for ln in lines if "PUID=" in ln and "PGID" not in ln], ["PUID=1234"])
        self.assertEqual([ln for ln in lines if "ACCESSION_HTTP_PORT=" in ln], ["ACCESSION_HTTP_PORT=8095"])

    def test_r7_the_fix_for_a_directory_with_other_files_keeps_the_name(self) -> None:
        self.sb.dir.mkdir(parents=True)
        (self.sb.dir / "notes.txt").write_text("mine\n")
        err = self.fails(self.sb.run("--yes", "--name", "lab"))
        self.assertIn("holds other files", err)
        self.assertIn("--name lab", err)

    def test_r7_composes_progress_lines_are_not_shown_as_the_error(self) -> None:
        self.installed()
        self.sb.set("up_fails")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("something broke", err)
        self.assertNotIn("Creating", err)
        self.assertNotIn("Created", err)

    def test_r7_agent_check_without_a_handed_over_token_says_how_to_hand_one_over(self) -> None:
        self.installed()
        self.ok(self.sb.helper("agent", "add", "bot"))
        (self.sb.dir / "agents" / "bot.env").unlink()
        out = self.sb.helper("agent", "check", "bot").stdout
        self.assertNotIn("(it was made in Settings", out)
        self.assertIn("agent rotate bot", out)

    def test_r7_an_unfinished_install_is_not_cleared_while_another_container_uses_the_place(self) -> None:
        """The conflict check comes before the clean-up of an unfinished install."""
        self.kill_at("up")
        self.fails(self.sb.run("--yes"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        self.other_install(str(self.sb.dir), name="squatter", project="squatter", status="running")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("other containers", err)
        self.assertTrue((self.sb.dir / "compose.yaml").exists())
        self.assertEqual(self.record()["state"], ["installing"])

    def test_r7_every_command_that_asks_the_app_names_the_unfinished_restore(self) -> None:
        """While the journal says started the app refuses all but a restore (76 restore_unfinished):
        each helper command that asks it says so, and the way out, never "start it"."""
        name = self.part_restored()
        cases = (("hosts", "list"), ("agent", "check", "bot"), ("agent", "add", "bot2"), ("setup-link",),
                 ("backup",), ("https", "on"))
        for cmd in cases:
            with self.subTest(cmd=" ".join(cmd)):
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("part-restored", err)
                self.assertIn("restore NAME", err)
                self.assertNotIn("Start it with", err)
                self.assertNotIn("helper start", err)
        self.assertIn(name, self.fails(self.sb.helper("backup")))

    def test_r7_doctor_passes_the_apps_own_doctor_through_while_part_restored(self) -> None:
        self.part_restored()
        self.sb.set("run_progress")
        res = self.sb.helper("doctor")
        self.assertNotIn("Creating", res.stdout)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("restore_journal: a restore into /data did not finish (op byhand)", res.stdout)
        self.assertNotIn("helper start", res.stdout)

    def test_r7_doctor_counts_the_apps_own_failures(self) -> None:
        self.installed()
        self.sb.fake_data_owner(1000, 1000)
        self.ok(self.sb.helper("doctor"))
        self.sb.set("ready_despite_journal")
        self.sb.set("journal", "started|byhand|/backups/other.zip")
        res = self.sb.helper("doctor")
        self.assertIn("FAIL  restore_journal", res.stdout)
        self.assertNotEqual(res.returncode, 0)

    def test_r7_a_76_from_the_app_is_said_where_the_helper_hid_the_output(self) -> None:
        """The app answered /readyz, then refused (a restore began by hand in between): the
        refusal and its reason reach the terminal even where the call hides the output."""
        self.installed()
        self.ok(self.sb.helper("agent", "add", "bot"))
        self.sb.set("ready_despite_journal")
        self.sb.set("journal", "started|byhand|/backups/other.zip")
        res = self.sb.helper("agent", "list")
        self.assertIn('the app refused "tokens"', res.stderr)
        self.assertIn("part-restored", res.stderr)
        self.assertIn("restore NAME", res.stderr)
        err = self.fails(self.sb.helper("hosts", "list"))
        self.assertIn('the app refused "hosts"', err)

    def test_r7_a_restore_over_a_part_restored_catalog_promises_no_safety_copy(self) -> None:
        name = self.part_restored()
        self.sb.set("journal", "started||/backups/other.zip")  # by hand: no op
        out = self.ok(self.sb.helper("restore", name, "--yes"))
        self.assertIn("part-restored (a restore of /backups/other.zip did not finish)", out)
        self.assertIn("No safety copy can be made of a part-restored catalog", out)
        self.assertNotIn("Lost from the running catalog", out)
        self.assertNotIn("op -", out)

    # Round 8 ---------------------------------------------------------------------------------

    def unreadable_journal(self) -> None:
        """A claimed install whose app cannot open its restore journal (/data/locks owned by
        another UID): the app reports it as started, unreadable, and will not start."""
        self.sb.set("journal", "started||")
        self.sb.set("journal_unreadable", "Permission denied")
        self.ok(self.sb.helper("stop"))

    def stops(self, before: int) -> list[str]:
        return [c for c in self.sb.calls()[before:] if c.startswith("docker stop")]

    def test_r8_a_journal_the_app_cannot_read_is_never_taken_for_part_restored(self) -> None:
        self.installed()
        self.ok(self.sb.helper("backup"))
        name = "accession-backup-20260101T000000Z-0000abc1.zip"
        self.unreadable_journal()
        st = self.sb.helper("status").stdout
        self.assertIn("cannot read its restore journal (Permission denied)", st)
        self.assertNotIn("part-restored", st)
        self.assertNotIn("restore NAME", st)
        doc = self.sb.helper("doctor")
        self.assertNotEqual(doc.returncode, 0)
        self.assertIn("cannot read its restore journal (Permission denied)", doc.stdout)
        self.assertNotIn("part-restored", doc.stdout)
        for cmd in (("restore", name, "--yes"), ("backup",), ("start",), ("hosts", "list")):
            with self.subTest(cmd=" ".join(cmd)):
                before = len(self.sb.calls())
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("cannot read its restore journal (Permission denied)", err)
                self.assertIn("chown", err)
                self.assertNotIn("part-restored", err)
                self.assertNotIn("no safety copy", err.lower())
                self.assertFalse(self.stops(before))
                self.assertFalse(self.restores())
                self.assertNotIn("op", self.record())
        # Fixed (ownership), everything works, and the catalog was never replaced.
        (self.sb.state / "journal_unreadable").unlink()
        self.sb.set("journal", "none||")
        self.ok(self.sb.helper("start"))
        self.assertFalse(self.restores())

    def test_r8_an_update_or_rollback_on_a_journal_the_app_cannot_read_changes_nothing(self) -> None:
        self.rolled_forward()
        self.unreadable_journal()
        for cmd in (("rollback", "--yes"), ("update", "--no-backup"), ("update",)):
            with self.subTest(cmd=" ".join(cmd)):
                before = len(self.sb.calls())
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("cannot read its restore journal", err)
                self.assertFalse(self.stops(before))
                self.assertNotIn("op", self.record())
                self.assertNotIn("--no-backup", err)

    def test_r8_finish_and_undo_wait_until_the_journal_can_be_read(self) -> None:
        self.rollback_killed_at("stop")
        self.sb.set("journal", "started||")
        self.sb.set("journal_unreadable", "Permission denied")
        for mode in ("--finish", "--undo"):
            with self.subTest(mode=mode):
                before = len(self.sb.calls())
                err = self.fails(self.sb.helper("rollback", mode))
                self.assertIn("cannot read its restore journal (Permission denied)", err)
                self.assertFalse(self.restores())
                self.assertFalse(self.stops(before))
                self.assertEqual(self.record()["op"], ["rollback"])
                self.assertNotIn("op_safety", self.record())

    def test_r8_a_refused_safety_copy_goes_on_only_when_the_journal_says_started(self) -> None:
        """76 from the safety copy, the journal readable and not started: it stops, with the
        app's reason, and restores nothing (no copy is never taken for "part-restored")."""
        self.installed()
        self.ok(self.sb.helper("backup"))
        name = "accession-backup-20260101T000000Z-0000abc1.zip"
        self.sb.set("backup_refuses")
        err = self.fails(self.sb.helper("restore", name, "--yes"))
        self.assertFalse(self.restores())
        self.assertIn("/data/locks cannot be written", err)
        self.assertNotIn('"touched"', err)
        self.assertNotIn("op", self.record())

    def test_r8_a_restore_over_a_part_restored_catalog_lists_what_was_set_aside(self) -> None:
        name = self.part_restored()
        out = self.ok(self.sb.helper("restore", name, "--yes"))
        self.assertNotIn("Keeping a copy of the catalog as it is now", out)
        self.assertNotIn('no "before" to keep', out)
        self.assertIn("No safety copy can be made of a part-restored catalog", out)
        # The app's line for the folder it kept, its delete command pinned to this install.
        self.assertIn("/data/.restore-kept-byhand holds the catalog as it was before the restore of /backups/", out)
        self.assertIn("delete it from the compose directory: docker compose -p ", out)
        self.assertIn("--entrypoint sh accession -c 'cd /data && rm -rf .restore-kept-byhand'", out)
        # status lists it too, until it is deleted.
        st = self.ok(self.sb.helper("status"))
        self.assertIn("Kept aside:", st)
        self.assertIn("/data/.restore-kept-byhand holds the catalog as it was", st)
        self.ok(self.sb.helper("stop"))
        st = self.sb.helper("status").stdout
        self.assertIn("/data/.restore-kept-byhand holds the catalog as it was", st)
        self.ok(self.sb.helper("start"))
        (self.sb.state / "kept_aside").unlink()
        self.assertNotIn("Kept aside:", self.ok(self.sb.helper("status")))

    def test_r8_the_apps_line_for_a_journal_it_cannot_read_is_shown_never_a_diagnosis_of_its_own(self) -> None:
        """Contract 4: `readable: false` alone is "cannot tell" (whatever `unreadable` says),
        and the app's own line (with its advice) is shown, never the helper's diagnosis."""
        self.installed()
        self.sb.set("journal", "started||")
        self.sb.set("journal_unreadable_kind_only")
        self.ok(self.sb.helper("stop"))
        st = self.sb.helper("status").stdout
        self.assertIn("cannot tell whether a restore was cut off: the app cannot read its restore journal", st)
        self.assertNotIn("part-restored", st)
        (self.sb.state / "journal_unreadable_kind_only").unlink()
        self.sb.set("journal_unreadable", "Permission denied")
        err = self.fails(self.sb.helper("start"))
        self.assertIn("The app says: cannot read the restore journal /data/locks/restore-journal.json: Permission denied.", err)
        self.assertIn("not a sign that a restore was cut off", err)
        # The app's own words (contract 6), its compose command pinned to this install; the
        # helper's own chown for this install (then its status) is read first.
        self.assertIn("check again with `docker compose -p accession --project-directory ", err)
        self.assertIn("run --rm --no-deps accession accession-admin restore --status`", err)
        self.assertNotIn("`docker compose run", err)
        self.assertLess(err.index("sudo chown -R 1000:1000 ~/accession/data, then: ~/accession/accession status"), err.index("The app says:"))

    def test_r8_a_server_that_finds_its_journal_unreadable_is_never_called_part_restored(self) -> None:
        self.installed()
        self.ok(self.sb.helper("stop"))
        self.sb.set("unreadable_on_up")
        err = self.fails(self.sb.helper("start"))
        self.assertIn("Accession did not start: the app cannot read its restore journal (Permission denied)", err)
        self.assertNotIn("part-restored", err)
        self.assertNotIn("restore NAME", err)

    def test_r8_no_safety_copy_is_decided_again_on_every_pass(self) -> None:
        """A marker with op_safety=- (none could be made: the catalog was part-restored then);
        the journal now readable and none: the catalog is whole, so --finish makes the copy
        before the restore runs."""
        self.rollback_killed_at("restore")
        rec = (self.sb.dir / "accession.record").read_text()
        rec = "\n".join(l for l in rec.splitlines() if not l.startswith("op_safety=")) + "\nop_safety=-\n"
        (self.sb.dir / "accession.record").write_text(rec)
        self.sb.set("journal", "none||")
        before = len(self.sb.calls())
        out = self.ok(self.sb.helper("rollback", "--finish"))
        calls = self.sb.calls()[before:]
        keep = [i for i, c in enumerate(calls) if "backup --keep" in c]
        restore = [i for i, c in enumerate(calls) if " restore " in c and "--status" not in c and "--verify-only" not in c]
        self.assertTrue(keep, calls)
        self.assertTrue(restore, calls)
        self.assertLess(keep[0], restore[0])
        self.assertNotIn("No safety copy", out)

    def test_r8_no_safety_copy_stays_when_the_journal_still_says_started(self) -> None:
        self.rollback_killed_at("restore")
        rec = (self.sb.dir / "accession.record").read_text()
        rec = "\n".join(l for l in rec.splitlines() if not l.startswith("op_safety=")) + "\nop_safety=-\n"
        (self.sb.dir / "accession.record").write_text(rec)
        self.sb.set("journal", "started|byhand|/backups/other.zip")
        before = len(self.sb.calls())
        self.sb.helper("rollback", "--finish")
        self.assertFalse([c for c in self.sb.calls()[before:] if "backup --keep" in c])

    def test_r8_update_on_a_part_restored_catalog_is_refused_before_anything_changes(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.ok(self.sb.helper("backup"))
        self.sb.set("journal", "started|byhand|/backups/other.zip")
        self.ok(self.sb.helper("stop"))
        for cmd in (("update", "--no-backup"), ("update",), ("rollback", "--yes"), ("start",)):
            with self.subTest(cmd=" ".join(cmd)):
                before = len(self.sb.calls())
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("part-restored", err)
                self.assertIn("restore NAME", err)
                self.assertNotIn("--no-backup", err)
                self.assertNotIn('"touched"', err)
                self.assertNotIn("op", self.record())
                self.assertFalse([c for c in self.sb.calls()[before:] if "backup --keep" in c])
        # The way out it names works.
        self.ok(self.sb.helper("restore", "accession-backup-20260101T000000Z-0000abc1.zip", "--yes"))
        self.ok(self.sb.helper("update"))

    def test_r8_a_refused_backup_shows_the_apps_reason_not_its_json(self) -> None:
        """The app is up; its backup before the update refuses (76 for a reason of its own)."""
        self.claimed_install_at("1.0.0-rc.0")
        self.sb.set("backup_refuses")
        err = self.fails(self.sb.helper("update"))
        self.assertIn("/data/locks cannot be written", err)
        self.assertNotIn('"touched"', err)
        self.assertNotIn('"result"', err)
        self.assertNotIn("--no-backup", err)
        self.assertNotIn("op", self.record())

    def volume_removed(self) -> None:
        """A Docker Desktop install whose container and catalog volume were removed by hand."""
        self.desktop()
        self.installed()
        self.ok(self.sb.helper("agent", "add", "bot"))
        self.sb.set("containers", "")
        self.sb.set("volumes", "")

    def test_r8_asking_creates_no_volume_and_no_network(self) -> None:
        self.volume_removed()
        nets = (self.sb.state / "networks").read_text()
        for cmd in (("status",), ("doctor",), ("logs",), ("setup-link",), ("hosts", "list"), ("agent", "list"),
                    ("agent", "check", "bot"), ("backup",)):
            with self.subTest(cmd=" ".join(cmd)):
                res = self.sb.helper(*cmd)
                self.assertEqual(self.volumes(), [])
                self.assertEqual((self.sb.state / "networks").read_text(), nets)
                self.assertNotIn("part-restored", res.stdout + res.stderr)
        self.assertIn("accession_accession-data is missing", self.sb.helper("status").stdout)
        self.assertIn("accession_accession-data is missing", self.fails(self.sb.helper("backup")))
        self.assertIn("accession_accession-data is missing", self.fails(self.sb.helper("start")))
        self.assertEqual(self.volumes(), [])

    def test_r8_asking_never_downloads_an_image_or_makes_a_network(self) -> None:
        self.installed()
        self.ok(self.sb.helper("stop"))
        img = [ln.split("image:")[1].split("#")[0].strip() for ln in (self.sb.dir / "compose.yaml").read_text().splitlines() if "image:" in ln][0]
        self.sb.set("image_missing", img + "\n")
        st = self.sb.helper("status").stdout
        self.assertFalse((self.sb.state / "pulled").exists())
        self.assertIn("not on this computer", st)
        (self.sb.state / "image_missing").unlink()
        self.sb.set("networks", "")
        st = self.sb.helper("status").stdout
        self.assertEqual((self.sb.state / "networks").read_text(), "")
        self.assertIn("network", st)

    def leftover(self, prefix: str, state: str = "created", cid: str = "cleft") -> None:
        path = self.sb.state / "containers"
        have = path.read_text() if path.exists() else ""
        self.sb.set("containers", have + f"{prefix}_accession|accession|{self.sb.dir}|{IMAGE}|{state}|{cid}\n")

    def test_r8_a_leftover_is_proven_by_the_recorded_containers_id(self) -> None:
        self.installed()
        cid = self.record()["container_id"][0]
        self.leftover("0123456789ab")  # named like one, but not after this install's container
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("other containers use this install", err)
        self.assertNotIn("docker rm cleft", self.sb.calls())
        self.sb.set("containers", "\n".join(ln for ln in (self.sb.state / "containers").read_text().splitlines()
                                            if "cleft" not in ln) + "\n")
        self.leftover(cid[:12])
        out = self.ok(self.sb.helper("restart"))
        self.assertIn("never started", out)
        self.assertNotIn("cleft", self.containers())

    def test_r8_a_leftover_that_starts_before_its_removal_is_never_forced(self) -> None:
        self.installed()
        self.leftover(self.record()["container_id"][0][:12])
        self.sb.set("starts_before_rm", "cleft")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("may have started meanwhile", err)
        self.assertFalse([c for c in self.sb.calls() if c.startswith("docker rm -f")])
        self.assertIn("cleft", self.containers())

    def test_r8_a_leftover_that_starts_between_the_scan_and_the_proof_is_left_alone(self) -> None:
        """The scan saw it created; by the time it is looked at it runs: a conflict, never removed."""
        self.installed()
        self.leftover(self.record()["container_id"][0][:12])
        self.sb.set("starts_before_inspect", "cleft")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("other containers use this install", err)
        self.assertFalse([c for c in self.sb.calls() if c.startswith("docker rm")])
        self.assertIn("cleft", self.containers())

    def test_r8_a_fresh_install_never_removes_an_earlier_installs_leftover(self) -> None:
        self.leftover("0123456789ab")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("other containers already use", err)
        self.assertFalse([c for c in self.sb.calls() if c.startswith("docker rm")])
        self.assertNotIn("Removed", err)
        self.assertIn("cleft", self.containers())

    def test_r8_start_says_what_docker_did_with_a_looping_container(self) -> None:
        self.installed()
        self.sb.set("journal", "started|byhand|/backups/x.zip")
        self.sb.set("stop_ignored")
        err = self.fails(self.sb.helper("start"))
        self.assertIn("Docker did not stop it", err)
        self.assertNotIn("is stopped now", err)
        (self.sb.state / "stop_ignored").unlink()
        err = self.fails(self.sb.helper("start"))
        self.assertIn("is stopped now", err)

    def test_r8_doctor_and_status_with_a_marker_run_the_apps_checks_and_show_both(self) -> None:
        self.rollback_killed_at("stop")
        doc = self.sb.helper("doctor").stdout
        self.assertIn("App checks", doc)
        self.assertNotIn("accession start)", doc)
        self.sb.set("journal", "started|someone-else|/backups/x.zip")
        st = self.sb.helper("status").stdout
        self.assertIn("rollback --finish", st)
        self.assertIn("part-restored by another restore (a restore of /backups/x.zip, op someone-else", st)

    def test_r8_a_backups_folder_made_again_under_a_running_app_is_seen(self) -> None:
        self.installed()
        shutil.rmtree(self.sb.dir / "backups")
        err = self.fails(self.sb.helper("backup"))
        self.assertIn("accession restart", err)
        (self.sb.dir / "backups").mkdir()
        self.sb.set("backups_replaced")
        err = self.fails(self.sb.helper("backup"))
        self.assertIn("not ~/accession/backups/ any more", err)
        self.assertEqual(self.backups_made(), 0)
        self.assertIn("/backups is not ~/accession/backups/ any more", self.sb.helper("doctor").stdout)
        self.assertEqual(list((self.sb.dir / "backups").iterdir()), [])
        (self.sb.state / "backups_replaced").unlink()
        self.ok(self.sb.helper("backup"))

    def test_r8_a_full_directory_is_never_answered_with_another_install(self) -> None:
        self.installed()
        other = self.sb.dir.parent / "other"
        other.mkdir()
        (other / "notes.txt").write_text("mine\n")
        err = self.fails(self.sb.run("--yes", "--dir", str(other)))
        self.assertNotIn("--dir ~/accession", err)
        self.assertIn("--dir ~/other-2", err)

    def test_r8_a_directory_left_with_only_its_backups_takes_an_install_and_keeps_them(self) -> None:
        self.installed()
        self.ok(self.sb.helper("backup"))
        self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.sb.dir.mkdir(exist_ok=True)
        (self.sb.dir / "backups").mkdir(exist_ok=True)
        kept = self.sb.dir / "backups" / "accession-backup-20260101T000000Z-0000abc1.zip"
        kept.write_text("zip")
        out = self.ok(self.sb.run("--yes"))
        self.assertIn("Keeping ~/accession/backups/", out)
        self.assertNotIn("backups", self.record().get("dir", []))
        self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        self.assertTrue(kept.exists())

    def test_r8_uninstalls_command_to_run_again_keeps_delete_data(self) -> None:
        self.installed()
        err = self.fails(self.sb.helper("uninstall", "--delete-data"))
        self.assertIn("uninstall --delete-data", err)
        err = self.fails(self.sb.helper("uninstall", "--delete-data", tty="no\n"))
        self.assertIn("To uninstall after all: ~/accession/accession uninstall --delete-data", err)
        self.assertNotIn("To fix it", err)

    def test_r8_the_installer_file_does_not_run_the_helpers_commands(self) -> None:
        self.installed()
        before = len(self.sb.calls())
        err = self.fails(self.sb.run("stop"))
        self.assertIn("is the helper's command", err)
        self.assertFalse(self.stops(before))

    def test_r8_env_values_quoted_as_compose_reads_them(self) -> None:
        self.installed()
        env = self.sb.dir / ".env"
        text = env.read_text().replace("ACCESSION_HTTP_PORT=8080", 'ACCESSION_HTTP_PORT="8080"')
        env.write_text(text.replace("\n", "\r\n"))
        st = self.ok(self.sb.helper("status"))
        self.assertIn("Ready:               yes", st)
        self.assertNotIn('"8080"', st)
        env.write_text(env.read_text().replace("COMPOSE_PROJECT_NAME=accession", "export COMPOSE_PROJECT_NAME=other"))
        err = self.fails(self.sb.helper("restart"))
        fix = [ln.split("To fix it, run:  ")[1] for ln in err.splitlines() if "To fix it, run:" in ln][0]
        subprocess.run(["sh", "-c", fix.replace("~/", str(self.sb.home) + "/")], check=True)
        self.assertIn("export COMPOSE_PROJECT_NAME=accession", env.read_text())

    def test_r8_a_line_break_in_the_apps_answer_never_reaches_the_record(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.sb.set("backup_dest", "/srv/b\\nop_step=swap")
        self.ok(self.sb.helper("update"))
        kept = self.record()["kept"]
        self.assertTrue([k for k in kept if "|/srv/b op_step=swap/accession-backup-" in k], kept)
        self.assertNotIn("op_step", self.record())

    def test_r8_a_kept_name_with_a_bar_is_never_recorded(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.sb.set("kept_name_extra", "-a|b")
        err = self.fails(self.sb.helper("update"))
        self.assertIn("did not say where it wrote the backup", err)
        self.assertFalse([k for k in self.record().get("kept", []) if "a|b" in k])
        self.assertNotIn("op", self.record())

    def test_r8_a_kept_archive_outside_backups_is_removed_by_a_quoted_command(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.sb.set("backup_dest", "/srv/my backups")
        self.ok(self.sb.helper("update"))
        st = self.sb.helper("status").stdout
        self.assertIn("exec accession rm -- '/srv/my backups/accession-backup-", st)

    def test_r8_a_safety_copy_whose_answer_cannot_be_read_is_found_by_its_token(self) -> None:
        self.updated()
        self.sb.set("backup_answer_garbled")
        self.ok(self.sb.helper("rollback", "--yes"))
        r = self.record()
        self.assertEqual(r["return_backup"], ["accession-backup-20260102T000000Z-0000abc2-kept-pre-rollback.zip"])

    def test_r8_delete_data_keeps_bsd_rm_on_one_file_system(self) -> None:
        self.ok(self.sb.run("--yes"))
        real = shutil.which("rm", path=REAL_PATH) or "/bin/rm"
        (self.sb.bin / "rm").unlink(missing_ok=True)
        self.sb._stub("rm", "#!/bin/sh\n"
                      'if [ "$1" = --help ]; then echo "usage: rm [-f | -i] [-dIPRrvWx] file ..."; exit 1; fi\n'
                      'echo "$*" >>"$STUB_STATE/rm_calls"\n'
                      'a=""; for x in "$@"; do [ "$x" = -x ] || a="$a \\"$x\\""; done\n'
                      f'eval "exec {real} $a"\n')
        self.ok(self.sb.helper("uninstall", "--delete-data", tty=f"uninstall\n{self.sb.dir}\n"))
        # The deletion itself (not the probe that asks whether rm takes -x).
        self.assertIn("-rf -x -- ", (self.sb.state / "rm_calls").read_text())

    def test_r8_hosts_list_says_when_there_are_none(self) -> None:
        self.installed()
        self.assertIn("No other addresses", self.ok(self.sb.helper("hosts", "list")))

    def test_r8_status_says_when_data_is_gone_under_a_running_app(self) -> None:
        self.installed()
        (self.sb.dir / "data").rename(self.sb.dir.parent / "data-moved")
        self.assertIn("data/ is not there any more", self.sb.helper("status").stdout)

    # ---------------------------------------------------------------------------- round 9
    def r9_backup_name(self) -> str:
        self.ok(self.sb.helper("backup"))
        return sorted(p.name for p in (self.sb.dir / "backups").iterdir() if p.name.endswith(".zip"))[-1]

    def no_runs_since(self, before: int) -> list[str]:
        return [c for c in self.sb.calls()[before:] if " run --rm" in c]

    def test_r9_backups_on_another_folder_is_never_probed(self) -> None:
        """compose.override.yaml mounts a NAS folder at /backups: backups/ is not the app's
        /backups, so it is not probed; backup and doctor work."""
        self.installed()
        nas = self.sb.dir.parent / "nas"
        nas.mkdir()
        (self.sb.dir / "compose.override.yaml").write_text(
            f"services:\n  accession:\n    volumes:\n      - {nas}:/backups\n")
        self.sb.set("backups_replaced")  # a probe of backups/ would not be seen
        out = self.ok(self.sb.helper("backup"))
        self.assertIn("Backup saved: ~/nas/accession-backup-", out)
        self.assertIn("Copy ~/nas to another disk", out)
        self.assertFalse((self.sb.state / "probes").exists())
        doc = self.sb.helper("doctor").stdout
        self.assertNotIn("/backups is not", doc)

    def test_r9_a_live_app_whose_journal_cannot_be_read_stops_nothing(self) -> None:
        self.rolled_forward()
        name = self.r9_backup_name()
        self.sb.set("journal_unreadable", "Permission denied")
        st = self.sb.helper("status").stdout
        self.assertIn("cannot tell whether a restore was cut off", st)
        for cmd in (("restore", name, "--yes"), ("rollback", "--yes"), ("restart",), ("update",), ("update", "--no-backup")):
            with self.subTest(cmd=" ".join(cmd)):
                before = len(self.sb.calls())
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("cannot read its restore journal", err)
                after = self.sb.calls()[before:]
                self.assertFalse([c for c in after if c.startswith("docker stop") or " stop" in c or " down" in c or " up" in c], after)
                self.assertEqual((self.sb.state / "status").read_text().strip(), "running")
                self.assertNotIn("op", self.record())

    def adopted(self) -> None:
        """A volume made with `docker volume create` (no Compose label), installed with
        --use-existing-data."""
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|\n")
        self.ok(self.sb.run("--yes", "--use-existing-data"))

    def test_r9_an_adopted_volume_without_a_label_is_this_installs(self) -> None:
        self.adopted()
        self.assertEqual(self.record()["catalog_adopted"], ["accession_accession-data"])
        for cmd in (("status",), ("doctor",), ("backup",), ("hosts", "list"), ("agent", "list"), ("setup-link",),
                    ("restart",), ("stop",), ("start",), ("update",)):
            with self.subTest(cmd=" ".join(cmd)):
                r = self.sb.helper(*cmd)
                self.assertNotIn("not this install's", r.stdout + r.stderr)
        self.ok(self.sb.helper("stop"))
        self.ok(self.sb.helper("start"))
        name = self.r9_backup_name()
        self.ok(self.sb.helper("restore", name, "--yes"))

    def test_r9_an_unlabelled_volume_this_install_did_not_adopt_is_refused(self) -> None:
        self.desktop()
        self.ok(self.sb.run("--yes"))
        self.ok(self.sb.helper("stop"))
        # The same name, no label, not adopted (and the record names none).
        vols = (self.sb.state / "volumes").read_text().splitlines()
        self.sb.set("volumes", "\n".join(l.split("|")[0] + "|" if l.startswith("accession_accession-data") else l for l in vols) + "\n")
        err = self.fails(self.sb.helper("start"))
        self.assertIn("not this install's", err)
        self.assertIn("not this install's", self.sb.helper("status").stdout)

    def test_r9_an_adopted_volume_on_another_engine_is_refused(self) -> None:
        self.adopted()
        self.ok(self.sb.helper("stop"))
        self.sb.set("engine_id", "ENGINE-0002")
        r = self.sb.helper("start")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotEqual((self.sb.state / "status").read_text().strip(), "running")

    def compose_down(self) -> None:
        self.ok(self.sb.helper("stop"))
        calls = self.sb.calls()
        self.sb.set("containers", "")
        nets = self.sb.state / "networks"
        nets.write_text("".join(l + "\n" for l in nets.read_text().splitlines() if not l.startswith("accession_default")))
        del calls

    def test_r9_after_compose_down_the_reading_commands_say_so_plainly(self) -> None:
        self.installed()
        self.compose_down()
        st = self.sb.helper("status").stdout
        self.assertIn("Restore journal:     not asked: the network accession_default is missing", st)
        self.assertIn("Start it with:", st)
        self.assertNotIn("cannot tell", st)
        doc = self.sb.helper("doctor").stdout
        self.assertNotIn("doctor says more", doc)
        self.assertNotIn("cannot tell", doc)
        for cmd in (("hosts", "list"), ("setup-link",), ("backup",), ("agent", "list")):
            with self.subTest(cmd=" ".join(cmd)):
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("needs the app, which is not running", err)
                self.assertIn("start", err)
                self.assertNotIn("changed nothing", err)
        self.ok(self.sb.helper("start"))

    def test_r9_a_reading_command_on_a_journal_that_cannot_be_read_says_the_app_is_not_asked(self) -> None:
        self.installed()
        self.ok(self.sb.helper("stop"))
        self.sb.set("journal_unreadable", "Permission denied")
        err = self.fails(self.sb.helper("agent", "list"))
        self.assertIn("the app is not asked", err)
        self.assertNotIn("changed nothing", err)

    def test_r9_doctor_never_points_at_itself(self) -> None:
        self.installed()
        self.ok(self.sb.helper("stop"))
        self.sb.set("status_garbled")
        doc = self.sb.helper("doctor").stdout
        self.assertIn("cannot tell whether a restore was cut off", doc)
        self.assertNotIn("doctor says more", doc)

    def test_r9_a_damaged_journal_beside_set_aside_folders_points_at_the_apps_way_on(self) -> None:
        """Contract 5: the app's line names a forced restore by hand; the helper passes it on,
        pinned, and never says there is no way on."""
        self.installed()
        self.ok(self.sb.helper("stop"))
        self.sb.set("journal", "started||")
        self.sb.set("journal_damaged_previous")
        st = self.sb.helper("status").stdout
        self.assertIn("restore a backup: `docker compose -p accession --project-directory", st)
        self.assertIn("run --rm accession accession-admin restore /backups/NAME --force`", st)
        err = self.fails(self.sb.helper("start"))
        self.assertIn("the way on is the app's own advice", err)
        self.assertNotIn("nothing that changes the install goes on", err)
        self.assertIn("accession-admin restore /backups/NAME --force", err)

    def test_r9_a_resumed_restore_always_passes_its_own_archive(self) -> None:
        """Contract 5 refuses the same --op with another archive (op_mismatch) while started:
        --finish of a killed rollback passes the marker's own archive under its token."""
        self.rollback_killed_at("restore")
        self.ok(self.sb.helper("rollback", "--finish"))
        self.assertFalse((self.sb.state / "op_mismatch").exists())

    def test_r9_a_directory_of_backups_a_container_writes_into_is_refused(self) -> None:
        self.sb.dir.mkdir(parents=True)
        (self.sb.dir / "backups").mkdir()
        (self.sb.dir / "backups" / "accession-backup-20260101T000000Z-0000abc1.zip").write_bytes(b"x")
        self.sb.set("containers", f"other-app|other|/elsewhere|{IMAGE}|running|oid|bind::/elsewhere/data;bind::{self.sb.dir}/backups;|\n")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("is where the container other-app writes", err)
        self.assertNotIn("docker rm", err)
        self.assertFalse((self.sb.dir / "accession.record").exists())
        # Stopped: removing it is enough.
        self.sb.set("containers", f"other-app|other|/elsewhere|{IMAGE}|exited|oid|bind::/elsewhere/data;bind::{self.sb.dir}/backups;|\n")
        self.assertIn("docker rm other-app is enough", self.fails(self.sb.run("--yes")))

    def test_r9_an_app_older_than_the_journal_starts_and_updates(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.ok(self.sb.helper("stop"))
        img = (self.sb.dir / "compose.yaml").read_text().split("image:")[1].split()[0]
        self.sb.set("old_app_images", img + "\n")
        out = self.ok(self.sb.helper("start"))
        self.assertIn("keeps no restore journal", out)
        self.ok(self.sb.helper("stop"))
        out = self.ok(self.sb.helper("update", "--no-backup"))
        self.assertIn("keeps no restore journal", out)

    def test_r9_a_failure_that_is_not_a_usage_error_still_cannot_tell(self) -> None:
        self.installed()
        self.ok(self.sb.helper("stop"))
        for flag in ("status_fails", "status_fails_2"):
            with self.subTest(flag=flag):
                self.sb.set(flag)
                self.sb.set("restored", "x\n")  # status_fails answers only after a restore ran
                err = self.fails(self.sb.helper("start"))
                self.assertIn("could not be asked about its restore journal", err)
                self.assertNotIn("keeps no restore journal", err)
                (self.sb.state / flag).unlink()

    def test_r9_a_refusal_the_app_cannot_tell_shows_its_own_line(self) -> None:
        self.installed()
        self.sb.set("journal_unreadable", "Permission denied")
        self.sb.set("backup_refuses")
        err = self.fails(self.sb.helper("backup"))
        self.assertIn('the app refused "backup"', err)
        self.assertIn("The app says: cannot read the restore journal", err)
        self.assertNotIn("gave no reason", err)

    def test_r9_a_line_break_never_reaches_a_file_and_says_so(self) -> None:
        self.installed()
        name = self.r9_backup_name()
        rec = (self.sb.dir / "accession.record").read_text()
        self.sb.set("kept_name_extra", "\r")
        err = self.fails(self.sb.helper("restore", name, "--yes"))
        self.assertIn("holds a line break", err)
        self.assertNotIn("a full disk", err)
        self.assertEqual("\r" in (self.sb.dir / "accession.record").read_text(), False)
        del rec

    def test_r9_the_suggested_sed_renames_only_the_project_line(self) -> None:
        self.installed()
        env = self.sb.dir / ".env"
        env.write_text(env.read_text() + "X_COMPOSE_PROJECT_NAME=keep\n# COMPOSE_PROJECT_NAME=comment\nexport COMPOSE_PROJECT_NAME=other\n")
        err = self.fails(self.sb.helper("status"))
        cmd = [l for l in err.splitlines() if "sed -i.bak" in l][0].split("run:", 1)[1].strip().replace("~/", f"{self.sb.dir.parent}/")
        subprocess.run(["sh", "-c", cmd], check=True, cwd=self.sb.dir)
        text = env.read_text()
        self.assertIn("X_COMPOSE_PROJECT_NAME=keep", text)
        self.assertIn("# COMPOSE_PROJECT_NAME=comment", text)
        self.assertIn("export COMPOSE_PROJECT_NAME=accession", text)

    def test_r9_no_safety_copy_after_this_operations_own_restore(self) -> None:
        """op_safety=- and the journal says this operation's own restore completed: the catalog
        is the restored one, so no copy is made of it."""
        self.rollback_killed_at("restore")
        rec = (self.sb.dir / "accession.record").read_text()
        tok = [l.split("=", 1)[1] for l in rec.splitlines() if l.startswith("op_token=")][0]
        rec = "\n".join(l for l in rec.splitlines() if not l.startswith("op_safety=")) + "\nop_safety=-\n"
        (self.sb.dir / "accession.record").write_text(rec)
        self.sb.set("journal", f"completed|{tok}|/backups/x.zip")
        before = len(self.sb.calls())
        self.sb.helper("rollback", "--finish")
        self.assertFalse([c for c in self.sb.calls()[before:] if "backup --keep" in c])

    def test_r9_one_offs_are_never_made_on_what_is_not_this_installs(self) -> None:
        cases = ("label", "backups", "data", "engine")
        for case in cases:
            with self.subTest(case=case):
                self.tearDown()
                self.setUp()
                if case == "label":
                    self.desktop()
                self.ok(self.sb.run("--yes"))
                self.ok(self.sb.helper("stop"))
                if case == "label":
                    vols = (self.sb.state / "volumes").read_text().splitlines()
                    self.sb.set("volumes", "\n".join(l.split("|")[0] + "|someone" if l.startswith("accession_accession-data") else l for l in vols) + "\n")
                elif case == "backups":
                    (self.sb.dir / "backups").rename(self.sb.dir.parent / "b-moved")
                elif case == "data":
                    (self.sb.dir / "data").rename(self.sb.dir.parent / "d-moved")
                else:
                    self.sb.set("engine_id", "ENGINE-0002")
                before = len(self.sb.calls())
                self.sb.helper("status")
                self.assertFalse(self.no_runs_since(before), self.sb.calls()[before:])

    def test_r9_a_side_loaded_install_whose_image_is_gone(self) -> None:
        bundle = self.sb.make_bundle()
        self.ok(self.sb.run("--yes", "--bundle", str(bundle)))
        self.assertEqual(self.record()["image_from"], ["bundle"])
        self.ok(self.sb.helper("stop"))
        img = (self.sb.dir / "compose.yaml").read_text().split("image:")[1].split()[0]
        self.sb.set("image_missing", img + "\n")
        st = self.sb.helper("status").stdout
        self.assertIn(f"not asked: the image {img} is not on this computer", st)
        self.assertIn("update --bundle DIR", st)
        self.assertNotIn("doctor says more", st)
        self.assertNotIn("doctor says more", self.sb.helper("doctor").stdout)
        before = len(self.sb.calls())
        err = self.fails(self.sb.helper("start"))
        self.assertIn("update --bundle DIR", err)
        self.assertFalse([c for c in self.sb.calls()[before:] if " up" in c or "pull" in c or " run " in c], self.sb.calls()[before:])
        # The way back it names: the bundle's image loaded first, then all as usual.
        before = len(self.sb.calls())
        self.ok(self.sb.helper("update", "--bundle", str(bundle)))
        self.assertNotIn(img, (self.sb.state / "image_missing").read_text())
        self.assertFalse((self.sb.state / "pulled").exists() and img in (self.sb.state / "pulled").read_text())
        loads = [i for i, c in enumerate(self.sb.calls()[before:]) if c.startswith("docker load")]
        asks = [i for i, c in enumerate(self.sb.calls()[before:]) if "restore --status" in c]
        self.assertTrue(loads and asks and loads[0] < asks[0], self.sb.calls()[before:])
        self.assertEqual((self.sb.state / "status").read_text().strip(), "running")

    def test_r9_a_registry_install_whose_image_is_gone_downloads_it_on_start(self) -> None:
        self.installed()
        self.assertEqual(self.record()["image_from"], ["registry"])
        self.ok(self.sb.helper("stop"))
        img = (self.sb.dir / "compose.yaml").read_text().split("image:")[1].split()[0]
        self.sb.set("image_missing", img + "\n")
        st = self.sb.helper("status").stdout
        self.assertIn("start downloads it again", st)
        self.ok(self.sb.helper("start"))

    # Final round -----------------------------------------------------------------------------

    def test_rf_a_journal_unreadable_for_ownership_names_this_installs_fix(self) -> None:
        """/data/locks owned by another UID: doctor looks one level down, and every place the
        journal cannot be read gives the exact chown for this install, then status."""
        self.installed()
        (self.sb.dir / "data" / "locks").mkdir(exist_ok=True)
        self.sb.fake_data_owner(1000, 1000)
        self.assertIn("ok    data/ and what is in it are owned by 1000:1000", self.sb.helper("doctor").stdout)
        self.sb.set("locks_owner", "4242 4242")
        doc = self.sb.helper("doctor").stdout
        self.assertIn("data/locks is owned by 4242:4242 but the app runs as 1000:1000: sudo chown -R 1000:1000 ~/accession/data", doc)
        self.assertNotIn("ok    data/", doc)
        self.unreadable_journal()
        fix = "sudo chown -R 1000:1000 ~/accession/data, then: ~/accession/accession status"
        err = self.fails(self.sb.helper("start"))
        self.assertIn(fix, err)
        self.assertLess(err.index(fix), err.index("The app says:"))
        self.assertIn(fix, self.sb.helper("status").stdout)
        doc = self.sb.helper("doctor").stdout
        self.assertEqual(doc.count(fix), 1, doc)
        self.assertNotIn("doctor says more", doc)

    def test_rf_a_journal_unreadable_for_ownership_on_a_volume_names_the_volume_form(self) -> None:
        self.desktop()
        self.ok(self.sb.run("--yes"))
        img = (self.sb.dir / "compose.yaml").read_text().split("image:")[1].split()[0]
        self.unreadable_journal()
        fix = (f"docker run --rm --user 0 --entrypoint chown -v accession_accession-data:/w {img} -R 1000:1000 /w, "
               "then: ~/accession/accession status")
        self.assertIn(fix, self.fails(self.sb.helper("start")))
        self.assertNotIn("doctor says more", self.fails(self.sb.helper("start")))
        # Kind "damaged": no chown is offered.
        (self.sb.state / "journal_unreadable").unlink()
        self.sb.set("journal_unreadable_kind_only")
        self.assertNotIn("chown", self.fails(self.sb.helper("start")))

    def test_rf_status_never_offers_to_delete_what_an_unfinished_operation_needs(self) -> None:
        for op in ("rollback", "update", "restore"):
            with self.subTest(op=op):
                self.tearDown()
                self.setUp()
                if op == "rollback":
                    self.rollback_killed_at("up")
                elif op == "restore":
                    # The restore of a kept archive (a rollback's safety copy, as its way back says).
                    self.updated()
                    self.ok(self.sb.helper("rollback", "--yes"))
                    name = [k.split("|")[0] for k in self.record()["kept"] if "pre-rollback" in k][0]
                    self.kill_at("up")
                    self.fails(self.sb.helper("restore", name, "--yes"))
                    shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
                    self.assertIn(name, self.record()["op_archive"][0])
                else:
                    self.claimed_install_at("1.0.0-rc.0")
                    self.kill_at("up")
                    self.fails(self.sb.helper("update"))
                    shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
                r = self.record()
                kept = {k.split("|")[0] for k in r.get("kept", [])}
                needed = {r.get(k, [""])[0] for k in ("op_archive", "op_safety", "op_backup")} & kept
                self.assertTrue(needed, r)
                if op == "rollback":
                    self.assertEqual(len(needed), 2, r)
                lines = self.sb.helper("status").stdout.splitlines()
                head = [i for i, l in enumerate(lines) if "Kept backups (" in l][0]
                for name in needed:
                    at = [i for i, l in enumerate(lines) if i > head and name in l and "remove:" not in l]
                    self.assertTrue(at, lines)
                    self.assertIn(f"the unfinished {op} needs it", lines[at[0]])
                    self.assertNotIn("remove:", lines[at[0] + 1])
                    self.assertFalse([l for l in lines if "rm " in l and name in l], lines)

    def test_rf_an_admin_refusal_is_said_once_by_the_helper(self) -> None:
        self.installed()
        self.sb.set("ready_despite_journal")
        self.sb.set("journal", "started|byhand|/backups/other.zip")
        err = self.fails(self.sb.helper("hosts", "list"))
        self.assertIn('the app refused "hosts"', err)
        self.assertNotIn("error: a restore into /data did not finish", err)

    def test_rf_image_from_changes_only_with_the_image_the_install_runs(self) -> None:
        bundle = self.sb.make_bundle()
        self.ok(self.sb.run("--yes", "--bundle", str(bundle)))
        self.ok(self.sb.run("--yes"))  # the same version again, from the registry
        self.assertEqual(self.record()["image_from"], ["bundle"])

    def test_rf_an_interrupted_start_of_an_update_says_so_and_the_way_on(self) -> None:
        self.claimed_install_at("1.0.0-rc.0")
        self.sb.set("up_interrupted")
        err = self.fails(self.sb.helper("update"))
        self.assertNotIn("could not start Accession", err)
        self.assertIn("the update was interrupted", err)
        self.assertIn("update --finish continues it", err)

    def test_rf_a_newer_bundle_over_a_side_loaded_install_whose_image_is_gone(self) -> None:
        """The backup first needs the installed version's image: refused before anything
        changes, with the two ways on; --no-backup is one of them and works."""
        bundle = self.sb.make_bundle()
        self.ok(self.sb.run("--yes", "--bundle", str(bundle)))
        self.ok(self.sb.helper("stop"))
        img = (self.sb.dir / "compose.yaml").read_text().split("image:")[1].split()[0]
        self.sb.set("image_missing", img + "\n")
        self.sb.set("no_registry")
        newer = self.sb.tmp / "accession-1.0.1-amd64"
        shutil.copytree(bundle, newer)
        (newer / "compose.yaml").write_text((newer / "compose.yaml").read_text().replace(VERSION, "1.0.1"))
        names = ["image.tar.gz", "compose.yaml", ".env.example", "install.sh"]
        (newer / "SHA256SUMS").write_text("".join(f"{sha256(newer / n)}  {n}\n" for n in names))
        rec = (self.sb.dir / "accession.record").read_text()
        before = len(self.sb.calls())
        err = self.fails(self.sb.helper("update", "--bundle", str(newer)))
        self.assertIn(f"needs the image of {VERSION}", err)
        self.assertIn(f"the bundle of {VERSION}", err)
        self.assertIn("--no-backup", err)
        self.assertNotIn("pull", err)
        after = self.sb.calls()[before:]
        self.assertFalse([c for c in after if " up" in c or " run " in c or "pull" in c or c.startswith("docker load")], after)
        self.assertEqual((self.sb.dir / "accession.record").read_text(), rec)
        self.assertIn(VERSION, (self.sb.dir / "compose.yaml").read_text())
        self.ok(self.sb.helper("update", "--bundle", str(newer), "--no-backup"))
        self.assertIn("1.0.1", (self.sb.dir / "compose.yaml").read_text())
        self.assertEqual((self.sb.state / "status").read_text().strip(), "running")

    def test_rf_a_newer_bundle_over_a_running_app_whose_image_tag_is_gone_backs_up_in_it(self) -> None:
        """The app still runs (its image untagged): the backup is made in it, no image needed."""
        bundle = self.sb.make_bundle()
        self.ok(self.sb.run("--yes", "--bundle", str(bundle)))
        self.sb.set("claimed")
        img = (self.sb.dir / "compose.yaml").read_text().split("image:")[1].split()[0]
        self.sb.set("image_missing", img + "\n")
        self.sb.set("no_registry")
        newer = self.sb.tmp / "accession-1.0.1-amd64"
        shutil.copytree(bundle, newer)
        (newer / "compose.yaml").write_text((newer / "compose.yaml").read_text().replace(VERSION, "1.0.1"))
        names = ["image.tar.gz", "compose.yaml", ".env.example", "install.sh"]
        (newer / "SHA256SUMS").write_text("".join(f"{sha256(newer / n)}  {n}\n" for n in names))
        out = self.ok(self.sb.helper("update", "--bundle", str(newer)))
        self.assertIn("Backed up first", out)
        self.assertIn("1.0.1", (self.sb.dir / "compose.yaml").read_text())

    def test_r6_a_backup_from_a_newer_version_is_refused_before_the_stop(self) -> None:
        """`--verify-only --json` says schema_known false: refused while the app still runs."""
        self.updated()
        self.ok(self.sb.helper("backup"))
        name = "accession-backup-20260102T000000Z-0000abc2.zip"
        self.sb.set("schema_newer")
        err = self.fails(self.sb.helper("restore", name, "--yes"))
        self.assertIn("written by a newer Accession", err)
        self.assertFalse([c for c in self.sb.calls() if c.startswith("docker stop")])
        self.assertNotIn("op", self.record())

    def test_r6_the_record_pins_the_engine_at_install(self) -> None:
        self.installed()
        rec = self.sb.dir / "accession.record"
        self.assertIn("engine=ENGINE-0001\n", rec.read_text())
        rec.write_text("".join(ln for ln in rec.read_text().splitlines(True) if not ln.startswith("engine=")))
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("another Docker engine", err)
        self.assertNotIn("engine=", rec.read_text())

    def test_r6_docker_silence_while_stopping_keeps_the_marker(self) -> None:
        self.rolled_forward()
        self.sb.set("hook_ps", 'if [ -f "$STUB_STATE/stopped_once" ]; then echo "error during connect" >&2; exit 1; fi\n')
        self.sb.set("hook_stop", ': >"$STUB_STATE/stopped_once"\n')
        err = self.fails(self.sb.helper("rollback", tty="rollback\n"))
        self.assertIn("Docker did not answer", err)
        self.assertEqual(self.record()["op_step"], ["stop"])
        self.assertEqual(self.restores(), [])

    def test_r6_a_moved_install_waits_for_docker_to_answer(self) -> None:
        self.installed()
        new = self.sb.dir.parent / "accession-moved"
        self.sb.dir.rename(new)
        self.sb.dir = new
        rec = (new / "accession.record").read_text()
        self.sb.set("ps_fails")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("could not list Docker's containers", err)
        self.assertEqual((new / "accession.record").read_text(), rec)

    def test_r6_a_pre_release_install_is_refused_with_the_move(self) -> None:
        d = self.sb.dir
        d.mkdir(parents=True)
        shutil.copy(ROOT / "install.sh", d / "accession")
        shutil.copy(ROOT / "compose.yaml", d / "compose.yaml")
        (d / ".env").write_text("COMPOSE_PROJECT_NAME=accession\nPUID=1000\nPGID=1000\nACCESSION_HTTP_PORT=8080\n")
        calls = len(self.sb.calls())
        for res in (self.sb.run("--yes"), self.sb.helper("status"), self.sb.helper("start")):
            err = self.fails(res)
            self.assertIn("pre-release installer", err)
            self.assertIn("or this install's record is missing", err)
            self.assertIn("step 0a", err)
        self.assertFalse((d / "accession.record").exists())
        self.assertFalse([c for c in self.sb.calls()[calls:] if c.startswith(("docker ps", "docker inspect", "docker volume", "docker compose -p"))])

    # ======================================================= round 6: point fixes (P1-P3)

    def test_r6_docker_silence_about_the_volume_is_never_taken_for_absent(self) -> None:
        """P1: one `docker volume inspect` without an answer was read as "no such volume": the
        record said catalog_made=1, and the clean-up of the failed install deleted a catalog
        that was there before. Asked again, Docker says it is there: the usual refusal."""
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("volume_hiccups", "1")
        self.sb.set("up_fails")
        err = self.fails(self.sb.run("--yes"))
        self.assertEqual(self.volumes(), ["accession_accession-data"])
        self.assertIn("a Docker volume named accession_accession-data already exists", err)
        self.assertFalse(self.sb.calls_of("docker compose up"))

    def test_r6_docker_that_never_answers_about_the_volume_stops_the_install(self) -> None:
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("volume_hiccups", "50")
        self.sb.set("up_fails")
        err = self.fails(self.sb.run("--yes"))
        self.assertEqual(self.volumes(), ["accession_accession-data"])
        self.assertIn("Docker did not answer", err)
        self.assertFalse(self.sb.calls_of("docker compose up"))

    def test_r6_a_network_docker_was_silent_about_is_never_removed(self) -> None:
        self.sb.set("networks", "accession_default|accession\n")  # left by an earlier install
        self.sb.set("network_hiccups", "1")
        self.sb.set("up_fails")
        self.fails(self.sb.run("--yes"))
        self.assertIn("accession_default|accession", (self.sb.state / "networks").read_text())

    def test_r6_only_what_was_made_after_the_run_began_is_removed(self) -> None:
        """P1: removal needs both answers: Docker said "absent" before, and what is there now was
        created after the run began (an absent answer that was wrong leaves it)."""
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.sb.set("networks", "accession_default|accession\n")
        self.sb.set("volume_lies", "1")
        self.sb.set("network_lies", "1")
        self.sb.set("up_fails")
        err = self.fails(self.sb.run("--yes"))
        self.assertEqual(self.volumes(), ["accession_accession-data"])
        self.assertIn("accession_default|accession", (self.sb.state / "networks").read_text())
        self.assertIn("kept the Docker volume accession_accession-data", err)

    def failing_writes(self) -> None:
        """grep that cannot read (status 2, nothing out) and awk whose output comes out short."""
        q = shlex.quote
        for tool in ("grep", "awk"):
            (self.sb.bin / tool).unlink()
        self.sb._stub("grep", "#!/bin/sh\n"
                      'if [ -f "$STUB_STATE/write_fails" ]; then for a in "$@"; do case "$a" in */accession.record | */.env) [ "$1" = -v ] || [ "$1" = -vxF ] && { echo "grep: read error" >&2; exit 2; } ;; esac; done; fi\n'
                      f'exec {q(shutil.which("grep", path=REAL_PATH) or "/usr/bin/grep")} "$@"\n')
        self.sb._stub("awk", "#!/bin/sh\n"
                      f'{q(shutil.which("awk", path=REAL_PATH) or "/usr/bin/awk")} "$@" || exit $?\n'
                      'if [ -f "$STUB_STATE/write_fails" ] && [ -n "${KV_OUT:-}" ]; then : >"$KV_OUT"; fi\n')

    def test_r6_a_write_that_fails_leaves_the_record_and_env_as_they_were(self) -> None:
        """P2-a: `grep -v ... || true` took a failed read for an empty file, and the record or
        .env was replaced by what little followed."""
        for target in (".env", "accession.record"):
            with self.subTest(target=target):
                self.tearDown()
                self.setUp()
                self.installed()
                rec = (self.sb.dir / "accession.record").read_text()
                env = (self.sb.dir / ".env").read_text()
                self.failing_writes()
                self.sb.set("write_fails")
                # `https off` writes the record; the installer run again writes .env first.
                err = self.fails(self.sb.helper("https", "off") if target == "accession.record" else self.sb.run("--yes"))
                self.assertIn("could not write", err)
                self.assertEqual((self.sb.dir / "accession.record").read_text(), rec)
                self.assertEqual((self.sb.dir / ".env").read_text(), env)
                self.assertFalse(list(self.sb.dir.glob("*.tmp.*")) + list(self.sb.dir.glob(".env.tmp.*")))

    def test_r6_an_unfinished_install_is_checked_like_any_before_its_clean_up(self) -> None:
        """P2-b: the clean-up of state=installing ran before the engine, place and conflict checks."""
        self.kill_at("up")
        self.fails(self.sb.run("--yes"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        self.sb.set("engine_id", "ENGINE-0002")
        err = self.fails(self.sb.run("--yes"))
        self.assertIn("another Docker engine", err)
        self.assertTrue((self.sb.dir / "compose.yaml").exists())
        self.assertEqual(self.record()["state"], ["installing"])

    def test_r6_a_kept_backup_survives_a_fresh_start_of_an_unfinished_install(self) -> None:
        """P2-b: a kept archive no longer stops the fresh start (the advice was to delete the only
        backup); a kept= line whose file is gone is dropped."""
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.kill_at("up_start")  # after the backup, at `up -d`
        self.fails(self.sb.run("--yes", "--use-existing-data"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        first = self.PRE1
        self.assertTrue((self.sb.dir / "backups" / first).exists())
        res = self.sb.run("--yes", "--use-existing-data")
        self.ok(res)
        self.assertNotIn("only you remove", res.stderr)
        self.assertTrue((self.sb.dir / "backups" / first).exists())
        self.assertIn(first, " ".join(self.record()["kept"]))
        self.assertEqual(self.record()["state"], ["installed"])
        # Gone by hand meanwhile: its line goes too.
        self.tearDown()
        self.setUp()
        self.desktop()
        self.sb.set("volumes", "accession_accession-data|accession\n")
        self.kill_at("up_start")
        self.fails(self.sb.run("--yes", "--use-existing-data"))
        shutil.rmtree(self.sb.dir / ".accession.lock", ignore_errors=True)
        (self.sb.dir / "backups" / first).unlink()
        self.ok(self.sb.run("--yes", "--use-existing-data"))
        self.assertNotIn(first, " ".join(self.record()["kept"]))

    def test_r6_accept_engine_writes_nothing_before_the_acceptance(self) -> None:
        """P2-c: accept-engine recorded the place (check_home write) before the typed acceptance."""
        self.installed()
        self.sb.set("engine_id", "ENGINE-0002")
        rec = self.sb.dir / "accession.record"
        rec.write_text("".join(ln for ln in rec.read_text().splitlines(True) if not ln.startswith("home=")))
        before = rec.read_text()
        self.assertIn("did not match", self.fails(self.sb.helper("accept-engine", tty="no\n")))
        self.assertEqual(rec.read_text(), before)

    def test_r6_a_missing_data_or_backups_directory_stops_before_any_one_off_container(self) -> None:
        """P2-d: with a bind catalog, data/ and backups/ must be there (or links to directories)."""
        for gone in ("data", "backups"):
            with self.subTest(gone=gone):
                self.tearDown()
                self.setUp()
                before = self.claimed_install_at("1.0.0-rc.0")
                self.ok(self.sb.helper("stop"))
                shutil.rmtree(self.sb.dir / gone)
                for cmd in (("update",), ("start",)):
                    err = self.fails(self.sb.helper(*cmd))
                    self.assertIn(f"{gone}/ is missing", err)
                    self.assertIn("mount it", err)
                self.assertFalse(self.sb.calls_of("docker compose run"))
                self.assertEqual((self.sb.dir / "compose.yaml").read_text(), before)
        # A link to a directory is fine.
        elsewhere = self.sb.tmp / "nas-backups"
        elsewhere.mkdir()
        (self.sb.dir / "backups").symlink_to(elsewhere)
        self.ok(self.sb.helper("start"))

    def test_r6_an_update_never_moves_a_taken_port(self) -> None:
        """P2-e: port moves are for fresh installs; an update with the port taken stops first."""
        before = self.claimed_install_at("1.0.0-rc.0")
        self.ok(self.sb.helper("stop"))
        self.sb.set("listen_ports", "8080")
        self.sb.set("busy_ports", "8080")
        err = self.fails(self.sb.helper("update"))
        self.assertIn("port 8080 is in use by another program", err)
        self.assertEqual(self.sb.dotenv()["ACCESSION_HTTP_PORT"], "8080")
        self.assertEqual((self.sb.dir / "compose.yaml").read_text(), before)
        self.assertNotIn("op", self.record())

    def test_r6_restore_writes_nothing_before_the_confirmation(self) -> None:
        self.updated()
        loose = "accession-backup-20260105T000000Z-0000abc5.zip"
        (self.sb.dir / "backups" / loose).write_text("x")
        rec = self.sb.dir / "accession.record"
        before = rec.read_text()
        self.assertIn("did not match", self.fails(self.sb.helper("restore", loose, tty="no\n")))
        self.assertEqual(rec.read_text(), before)

    def test_r6_status_during_an_operation_points_only_at_its_ways_out(self) -> None:
        self.rollback_killed_at("stop")
        st = self.sb.helper("status").stdout
        self.assertIn("rollback --finish", st)
        self.assertNotIn("Start it with", st)

    def test_r6_finish_and_undo_act_only_on_their_own_kind_of_operation(self) -> None:
        self.rollback_killed_at("up")
        rec = self.sb.dir / "accession.record"
        before = (rec.read_text(), (self.sb.dir / "compose.yaml").read_text())
        for cmd in (("update", "--finish"), ("update", "--undo"), ("restore", "--finish"), ("restore", "--undo")):
            with self.subTest(cmd=cmd):
                err = self.fails(self.sb.helper(*cmd))
                self.assertIn("unfinished operation here is a rollback", err)
                self.assertIn("rollback --finish", err)
                self.assertEqual((rec.read_text(), (self.sb.dir / "compose.yaml").read_text()), before)
        self.ok(self.sb.helper("rollback", "--finish"))
        for cmd in (("update", "--finish"), ("rollback", "--undo"), ("restore", "--finish")):
            with self.subTest(cmd=cmd):
                res = self.sb.helper(*cmd)
                self.assertIn("nothing unfinished", res.stdout + res.stderr)

    def test_r6_a_one_off_of_this_install_still_running_is_waited_for_not_removed(self) -> None:
        """A helper killed while its one-off container ran: the next command names it as this
        install's admin command and says wait, never `docker rm -f`."""
        self.installed()
        d = self.sb.dir
        self.add_container(f"accession-accession-run-0a1b|accession|{d}|{IMAGE}|running|c-run|bind::{d}/data;bind::{d}/backups;|oneoff|0")
        err = self.fails(self.sb.helper("restart"))
        self.assertIn("still running", err)
        self.assertIn("accession-accession-run-0a1b", err)
        self.assertIn("wait", err)
        self.assertNotIn("docker rm", err)
        self.assertNotIn("other containers", err)
        # One that ended and was not removed (its `docker rm` failed) is not someone else's either.
        cf = self.sb.state / "containers"
        cf.write_text(cf.read_text().replace("|running|c-run|", "|exited|c-run|"))
        self.ok(self.sb.helper("restart"))

    def test_r6_logs_without_a_container_says_how_to_start(self) -> None:
        self.installed()
        self.sb.set("containers", "")
        err = self.fails(self.sb.helper("logs"))
        self.assertIn("accession start", err)
        self.assertNotIn("accession status", err)

    def test_r6_backup_says_where_the_app_wrote_it(self) -> None:
        self.installed()
        self.sb.set("backup_dest", "/data/backups")
        out = self.ok(self.sb.helper("backup"))
        self.assertIn("/data/backups/accession-backup-", out)
        self.assertNotIn("~/accession/backups", out)

    def test_r6_status_says_which_version_runs(self) -> None:
        self.installed()
        self.sb.set_installed_image(IMAGE.replace(VERSION, "1.0.0-rc.9"))
        st = self.ok(self.sb.helper("status"))
        self.assertIn(f"Accession {VERSION} in ~/accession", st)
        self.assertIn("compose.yaml names 1.0.0-rc.9", st)

    def test_r6_setup_link_writes_only_after_the_full_preamble(self) -> None:
        self.installed()
        rec = self.sb.dir / "accession.record"
        rec.write_text(rec.read_text() + "tailscale=on\n")
        self.sb.set("ts_mode", "running")
        self.sb.set("ts_serve", "https://box.tail1.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:8080\n\n")
        self.sb.set("engine_id", "ENGINE-0002")
        before = rec.read_text()
        self.fails(self.sb.helper("setup-link"))
        self.assertEqual(rec.read_text(), before)
        self.assertFalse((self.sb.state / "hosts").exists())

    def test_r6_delete_data_as_root_works_with_a_colon_in_the_path(self) -> None:
        d = self.sb.tmp / "a:b" / "accession"
        self.ok(self.sb.run("--yes", "--dir", str(d)))
        locked = d / "data" / "db" / "sub"
        locked.mkdir(parents=True)
        (locked / "f").write_text("x")
        locked.chmod(0o555)
        try:
            out = self.ok(self.sb.run("uninstall", "--delete-data", tty=f"uninstall\n{d}\n", script=d / "accession"))
        finally:
            unlock(locked)
        self.assertIn("Deleted: ", out)
        self.assertFalse((d / "data").exists())

    def test_r6_an_interrupt_after_the_marker_is_cleared_points_at_status(self) -> None:
        """P3: STOP_NOTE still said `rollback --finish` after the marker was gone."""
        self.needs_ps()
        self.sb.set("ts_mode", "running")
        self.ok(self.sb.run("--yes", "--tailscale"))
        self.sb.set("claimed")
        self.sb.set_installed_image(IMAGE.replace(VERSION, "1.0.0-rc.0"))
        self.ok(self.sb.helper("update"))
        self.sb.set("interrupt_hosts")
        res = self.sb.helper("rollback", "--yes")
        self.assertEqual(res.returncode, 130, res.stdout + res.stderr)
        self.assertNotIn("op", self.record())
        self.assertNotIn("--finish", res.stderr)
        self.assertIn("status", res.stderr)


def unlock(path: Path) -> None:
    """Undo a chmod 000 (the sandbox may already be gone)."""
    try:
        path.chmod(0o755)
    except FileNotFoundError:
        pass


def _make_cases() -> None:
    for shell in available_shells():
        name = "TestInstallSh_" + Path(shell).name
        globals()[name] = type(name, (InstallerCases, unittest.TestCase), {"shell": shell})


_make_cases()


class TestScriptShape(unittest.TestCase):
    """Properties a `curl | sh` script must keep."""

    text = INSTALL_SH.read_text()

    def test_body_is_one_function_called_on_the_last_line(self) -> None:
        lines = [ln for ln in self.text.splitlines() if ln.strip()]
        self.assertEqual(lines[-1], 'accession_main "$@"')
        self.assertIn("accession_main() {", self.text)

    def test_no_eval_and_https_only_downloads(self) -> None:
        code = [ln for ln in self.text.splitlines() if not ln.lstrip().startswith("#")]
        self.assertFalse([ln for ln in code if "eval " in ln])
        self.assertIn("--proto '=https'", self.text)

    def test_parses_under_every_shell(self) -> None:
        for shell in available_shells():
            subprocess.run([shell, "-n", str(INSTALL_SH)], check=True)

    def test_never_writes_tz_allowed_hosts_or_base_url(self) -> None:
        for key in ("TZ", "ALLOWED_HOSTS", "BASE_URL"):
            self.assertNotIn(f"env_set {key} ", self.text)


if __name__ == "__main__":
    unittest.main()
