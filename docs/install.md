# Install Accession

## What you need

- A computer that stays on: a home server, a NAS that runs Docker, a mini PC, or a Mac. Linux or
  macOS, Intel/AMD or ARM.
- Docker, the free program that runs Accession in its own sealed box (a "container"). If you do
  not have it, the installer tells you the one command that installs it.

## Install it

Before v1.0 there is no published release yet, so the `releases/latest` lines below do not work:
install a release candidate from its bundle instead ([side-loading guide](guides/garage-agent-rc-sideload.md)).

Open a terminal on that computer (the window where you type commands) and paste this line. Run
it as yourself; it does not need `sudo`. If it stops and prints a command to fix something (for
example, starting Docker), run that command, then paste the line again.

```sh
curl -fsSL https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh | sh
```

Rather read the script before it runs? Download it, look, then run it:

```sh
curl -fsSLO https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh
less install.sh
sh install.sh
```

## What you will see

It takes a minute or two. The end looks like this (your version, addresses and code will differ):

```text
Accession 1.0.0 is installed and running.
  On this computer:    http://localhost:8080
  On your network:     http://192.168.1.20:8080
  Secure (built in):   https://192.168.1.20:8443
                       (your browser warns once: this server made its own certificate)

Finish setting up: open this link and create your administrator account.
  http://192.168.1.20:8080/setup#code=7KQ2-M9XA-4VTD
Or scan it with your phone:
```

and a QR code (a square barcode your phone's camera can open). Everything lives in `~/accession`
in your home folder: your catalog in `data/` (on a Mac, in a Docker volume instead; the summary
names it on its "Your catalog" line), backups in `backups/`. Already running Accession on this
computer? A second one needs its own folder and name:
`sh install.sh --dir ~/accession-lab --name accession-lab`.

## Open the link and create your account

Open the setup link, on this computer or by scanning the QR code with your phone. The page
already holds the one-time code. Type your name, a username and a password (12 characters or
more), and you are in. Book lookups on Open Library are ticked for you; untick them if you want
nothing to leave your network.

Lost the link? `~/accession/accession setup-link` shows it again.

## Optional: phones and the camera

Phones only let a web page use the camera on a secure (`https://`) address. Open Accession on
your phone, tap **Scan**, then **Switch to the secure address**. The phone warns once, because
your own server made the certificate: tap **Show Details** then **visit this website** (iPhone),
or **Advanced** then **Proceed** (Android). If you use [Tailscale](https://tailscale.com) with
HTTPS turned on for your tailnet, the installer offers a secure address with no warning at all:
answer yes, or add it later with `~/accession/accession https` (it tells Accession about the new
name itself). Without either, you can still photograph a barcode or type it.

## Optional: connect an AI agent

If an AI agent such as Hermes runs on this computer under its own account (here, `hermes`):

```sh
~/accession/accession agent add malcador --user hermes
```

It creates the agent, hands it its key, checks it can connect, and prints the few lines to paste
into the agent's settings. See the [agent guide](agent-guide.md).

## Optional: updates and backups

```sh
~/accession/accession update     # install the newest release; it makes a backup first
~/accession/accession rollback   # changed your mind? back to the version you had (and that backup)
~/accession/accession backup     # a full backup now, into ~/accession/backups
```

`update` backs up first even when the app is stopped (before setup is finished there is nothing to
back up, and it says so). `rollback` puts the earlier version back with the backup made before the
update: what changed in the catalog since then (works, photos) is no longer in the running app.
It checks that backup, shows how old it is and what is lost, and asks you to type `rollback`; then
it stops the app and makes a safety copy of the catalog as it is at that moment (so what was added
while it waited for you is in it), restores, and prints how to return to the safety copy
(`accession restore NAME`). Both are backups the app keeps (`…-kept-pre-update.zip` and
`…-kept-pre-rollback.zip` in `~/accession/backups`): the daily backups' retention never prunes them,
the helper never deletes them, and `accession status` lists them with their sizes and the command
that removes each. An update or rollback that did not finish (the computer went down, it was
killed) is shown by `accession status` with the command that finishes it and the one that undoes
it.

The installer installs only into a new or empty directory, or an install it made; an install you
made by hand is left alone (docs/deployment.md §2, step 0a moves it by a backup and a restore).
An install made by an earlier pre-release installer (it has no `accession.record`) is refused the
same way, and its helper changes nothing there: step 0a moves it too, by a backup and a restore.

A backup also runs by itself every day. Copy `~/accession/backups` to another disk now and then:
a backup on the same disk does not survive that disk.

## Optional: remove it

```sh
~/accession/accession uninstall                  # stops it; keeps your data and backups
~/accession/accession uninstall --delete-data    # deletes what it installed (it lists it and asks twice)
```

## Something went wrong

Run `~/accession/accession doctor`: it checks the computer and the app and says what to fix.
Then see [Troubleshooting](deployment.md#8-troubleshooting). Everything else (other ports,
answering on this computer only with `--local-only`, a reverse proxy, the settings file, restore)
is in the [deployment reference](deployment.md).
