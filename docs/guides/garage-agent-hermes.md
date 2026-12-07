# Accession on garage-agent, with Hermes "Malcador"

The maintainer's own install on the home server `garage-agent`. It is the ordinary install
([../install.md](../install.md)) plus the few things that are specific to this box: a port that is
already taken, an AI agent on the same machine, and a NAS for backup copies. Expect about half an
hour before you start entering the collection.

The release rehearsal (a second "lab" instance, phone and agent test matrices, restore drills, the
load test) is a separate job for the maintainer before a release:
[release-verification.md](release-verification.md). You do not need any of it to install.

## This box

- Ubuntu on x86_64 (amd64), Docker with the Compose plugin, Tailscale logged in.
- **Port 8080 belongs to another container** (gluetun). The installer notices and picks the next
  free port. This box's Accession has always lived on **8090**, so the commands below pass
  `--port 8090` to keep that address.
- **Your login is UID 1000.** The installer runs the container as whoever runs the installer, so
  `~/accession/data` and the backups belong to you and nothing needs `sudo`.
- **Hermes runs as the Unix account `hermes`.** Its Accession agent is called **`malcador`**.

Why the agent gets its own account: Hermes runs shell commands for whoever messages it, so the
rule "agents use the API, never the database" must also hold at the operating-system level. The
`hermes` account must not be in the `docker` group (that is as good as root: it could read the
catalog's files or open a shell in the container), must not read `~/accession/data` or `.env`,
must not use `sudo`, and must not share the container's UID. Its token sits in its own `0600`
files. `agent add` below checks all of that before it creates anything.

## 1. Install

```sh
curl -fsSL https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh | sh -s -- --port 8090
```

When it asks "Tailscale is running here. Also serve Accession on your tailnet with trusted HTTPS
(needed for phone cameras)?", answer yes. If Tailscale needs administrator rights for that, the installer prints the
exact `sudo tailscale serve …` line to run; run it. The summary then shows a
`Secure (Tailscale): https://garage-agent.<tailnet>.ts.net…` line beside the network and
built-in addresses.

Before the release is public, install the side-loaded candidate instead:
[garage-agent-rc-sideload.md](garage-agent-rc-sideload.md).

## 2. Create your account

Open the setup link the installer printed (or scan its QR code with your phone). With the
Tailscale route on, the link is the tailnet address, so open it on a device that runs Tailscale;
that address then becomes Accession's own address. Create your administrator: name, username,
password. Leave "Look up book details online (Open Library)"
ticked.

Then, in **Settings → People and accounts → Add an account**, create a **second administrator**
(for you or a trusted household member). If one password is lost, the other admin can set a new
one. A sole admin's password can also be reset from the host:
`cd ~/accession && docker compose exec -it accession accession-admin reset-password <username>`.
Keep both passwords in your password manager.

## 3. Phones

Install the Tailscale app on each phone and sign in. Open the `https://garage-agent.<tailnet>.ts.net`
address (the one the installer printed; `~/accession/accession status` shows it again), sign in,
and add it to the home screen. The camera works there with no certificate warning, and the
address answers only on your tailnet. Check once that `tailscale funnel status` shows nothing, so
the address is not on the internet.

On the home Wi-Fi without Tailscale, the built-in secure address also works after one warning per
phone ([../install.md](../install.md), "phones and the camera").

## 4. Connect Hermes

Start with read-only access:

```sh
~/accession/accession agent add malcador --user hermes --access read
```

It asks for your `sudo` password (to act as `hermes`), checks the isolation rules above, creates
the agent and its token, writes the token to `hermes`'s `~/.config/accession/token` and
`~/.hermes/.env`, installs the agent skill (and `accessionctl`, when `hermes` has `uv`, `pipx` or
Python 3.12) from the image with no download, checks the connection, and prints an `mcp_servers` block. Merge that block into
Hermes's config, then restart Hermes the way you normally do:

```sh
sudo -H -u hermes ${EDITOR:-nano} /home/hermes/.hermes/config.yaml
```

The block holds no secret; Hermes reads `${ACCESSION_TOKEN}` from its `.env`. It points at
`http://127.0.0.1:8090/mcp`, so Hermes never leaves the machine. Ask Hermes about a few things you
have entered ("do we own …?", "what is on …?"): the answers must match the app, with links back.

**Widen it when read-only works.** First let it suggest changes, which wait for you in
**Review**; later, once you trust it, let it change the catalog directly:

```sh
~/accession/accession agent access malcador propose
~/accession/accession agent access malcador write        # later
```

Each prints the block again with the new tool list: replace the `accession` entry in Hermes's
config with it and restart Hermes. The secret stays the same. Reading and logging your reading
and viewing history are separate: in **Settings → Agents → malcador**, tick **Read reading and
viewing history** and **Log reading and viewing**, give your own person access and make it the
**Default person**, then copy the new list into Hermes's config
(`cd ~/accession && docker compose exec -T accession accession-admin tokens snippet malcador | grep 'include:'`).
`agent access` changes only the catalog access (read, propose, write) and keeps these other ticks
as they are. Never
more than you need: whoever can message Hermes can ask it for anything its token allows.

Later: `~/accession/accession agent check malcador` re-runs the checks,
`agent rotate malcador` gives it a new secret, `agent remove malcador` takes it away.

## 5. Backups and the copy on the NAS

A full backup (catalog, photos, an export) runs every day into `~/accession/backups` and the last
seven are kept. A backup on the same disk does not survive that disk, so copy the archives to the
NAS every night. The archives belong to you, so your own crontab can do it. Replace
`<nas-user>`, `<nas-host>` and `<nas-path>` (your NAS login, its address, and the folder for the
copies):

```sh
ssh-keygen -t ed25519 -N "" -f ~/.ssh/accession-backup          # a key used only for this
ssh-copy-id -i ~/.ssh/accession-backup.pub <nas-user>@<nas-host>
( crontab -l 2>/dev/null; echo '30 3 * * * rsync -rt --ignore-existing -e "ssh -i $HOME/.ssh/accession-backup -o BatchMode=yes" $HOME/accession/backups/accession-backup-*.zip <nas-user>@<nas-host>:<nas-path>/' ) | crontab -
```

Take the first backup by hand and keep its fingerprint somewhere the NAS cannot change (your
password manager): `~/accession/accession backup` prints the archive's path and size, so take its SHA-256 from that
file (`sha256sum PATH`; `shasum -a 256 PATH` on macOS). A restore checks the archive against it ([../deployment.md](../deployment.md) §6). The archives hold password
hashes and reading history; encrypt them if a copy ever leaves your network.

## 6. Start entering the collection

- **Books:** Open Library is already on (you left it ticked at setup). Scan a book's ISBN on the
  phone and the details appear; nothing is saved until you tap Add.
- **Films and TV:** create a free TMDB account, copy the key from
  `https://www.themoviedb.org/settings/api`, and paste it into **Settings → Metadata sources →
  TMDB API key**. Saving the key tries it with TMDB and switches TMDB on. No restart.
- **Discs:** a DVD or Blu-ray barcode identifies a retail package, not a film, so it never
  matches a title by itself. Add the disc by hand (the barcode is saved with it, so the next scan
  finds it), then tap **Open title** next to it under Recent and use **Find metadata** there to
  fill in the title's details.
- Work shelf by shelf, so each shelf is one **Place**. Let Malcador answer questions and, once
  widened, propose corrections.

## Keeping it running

| When | What |
|---|---|
| Weekly | Glance at **Settings → Backups** (a recent backup, no warnings) and the NAS folder |
| Before a big session | `~/accession/accession backup` |
| Monthly, or on a security notice | `~/accession/accession update`, then `~/accession/accession doctor` |
| After restoring a backup | `~/accession/accession agent rotate malcador` (a restore never brings agent secrets back), then restart Hermes |
| When something looks wrong | `~/accession/accession doctor`, then [../deployment.md](../deployment.md) §8 |
