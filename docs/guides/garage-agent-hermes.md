# Slipcase on garage-agent, with Hermes "Malcador"

The maintainer's own install on the home server `garage-agent`. It is the ordinary install
([../install.md](../install.md)) plus the few things that are specific to this box: a port that is
already taken, an AI agent on the same machine, and a NAS for backup copies. Expect about half an
hour before you start entering the collection.

The release rehearsal (a second "lab" instance, phone and agent test matrices, restore drills, the
load test) is a separate job for the maintainer before a release:
[release-verification.md](release-verification.md). You do not need any of it to install.

## This box

- Ubuntu on amd64 with Docker, Compose 2.24 or newer and Tailscale.
- Slipcase uses port 8090 because gluetun already listens on 8080.
- The Docker-enabled operator owns `~/slipcase`. Hermes runs under the separate unprivileged
  account `hermes` and uses the Slipcase token named `malcador`.

## 1. Install

```sh
curl -fSLo install.sh --proto '=https' --proto-redir '=https' \
  https://github.com/Elemental-Development-Engineering/Slipcase/releases/latest/download/install.sh
sh install.sh --port 8090 --local-only
tailscale serve --bg http://127.0.0.1:8090
tailscale serve status
```

For an unpublished candidate, use the [bundle procedure](garage-agent-rc-sideload.md).

## 2. Create your account

Copy the setup link printed by the installer and replace its local origin with the HTTPS
origin shown by `tailscale serve status`. Open the resulting link on a tailnet device. This
sets Slipcase's base URL to the phone-friendly HTTPS address. Create your administrator and
leave Open Library enabled if you want barcode lookups.

In Settings → People and accounts, create a second administrator for recovery. Keep both
passwords in your password manager. You can also reset a password from the install directory
with `docker compose exec -it slipcase slipcase-admin reset-password USERNAME`.

## 3. Phones

Sign in to Tailscale on each phone. Open the HTTPS address shown by `tailscale serve status`,
sign in to Slipcase and add it to the home screen. Test the live camera on Scan. Confirm
`tailscale funnel status` shows no public route.

## 4. Connect Hermes

1. In Settings → Agents, enable MCP, then create `malcador` with `catalog:read`. Save the
   displayed token in the agent's secret store. The token appears once.
2. In the existing Hermes session, create or edit `~/.hermes/.env` as the agent account.
   Set `SLIPCASE_TOKEN` to the issued secret and restrict the file to mode `0600`.
   For CLI checks, use a separate mode `0600` file at `~/.config/slipcase/token` with just the
   token. Keep the Docker socket, operator files and sudo access outside the agent's permissions.
3. Merge the generated MCP snippet into `~/.hermes/config.yaml`. Set its URL to
   `http://127.0.0.1:8090/mcp` for this same-host runtime, keep the
   `${SLIPCASE_TOKEN}` reference and restart Hermes.
4. Ask about a few titles you have entered. The results should match the app and link to
   its entries. For CLI and skill setup, see the [agent guide](../agent-guide.md).

Grant `proposals:write` in Settings → Agents when you want Hermes to submit changes for Review.
Grant `catalog:write` if it should write directly. Set activity scopes and person grants
separately. After a scope change, refresh the snippet's tool list and restart Hermes. Rotate
or revoke the token in Settings → Agents.

## 5. Backups and the copy on the NAS

A full backup (catalog, photos, an export) runs every day into `~/slipcase/backups` and the last
seven are kept. A backup on the same disk does not survive that disk, so copy the archives to the
NAS every night. The archives belong to you, so your own crontab can do it. Replace
`<nas-user>`, `<nas-host>` and `<nas-path>` (your NAS login, its address, and the folder for the
copies):

```sh
ssh-keygen -t ed25519 -N "" -f ~/.ssh/slipcase-backup          # a key used only for this
ssh-copy-id -i ~/.ssh/slipcase-backup.pub <nas-user>@<nas-host>
( crontab -l 2>/dev/null; echo '30 3 * * * rsync -rt --ignore-existing -e "ssh -i $HOME/.ssh/slipcase-backup -o BatchMode=yes" $HOME/slipcase/backups/slipcase-backup-*.zip <nas-user>@<nas-host>:<nas-path>/' ) | crontab -
```

From `~/slipcase` run `docker compose exec slipcase slipcase-admin backup`. Save the archive's
printed SHA-256 in your password manager and compare it with the off-host copy. The archives
hold password hashes and reading history. Encrypt off-host copies. [Restore instructions](../deployment.md#restore)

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

Run Compose commands from `~/slipcase`.

| When | What |
|---|---|
| Weekly | Check Settings → Backups and the NAS copy |
| Before a big session | `docker compose exec slipcase slipcase-admin backup` |
| Before an upgrade | Save the current Compose file, back up, then run the installer for the new version. [Upgrade procedure](../deployment.md#5-upgrades) |
| After a restore | Rotate `malcador` in Settings → Agents, replace its token in Hermes and reconnect |
| When something looks wrong | `docker compose exec slipcase slipcase-admin doctor`. [Troubleshooting](../deployment.md#8-troubleshooting) |
