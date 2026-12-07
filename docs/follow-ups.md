# Follow-ups

Known gaps and later work in the installer and the restore path, found while building them. None
blocks a release; each is small unless it says otherwise. Checks that need a real host are in
[verification-pending.md](verification-pending.md) (V-20).

## Restore

- A kill in the middle of a takeover can leave the database and its WAL in different kept folders;
  each folder alone does not open as the catalog it was.
- An older image continuing a takeover a newer one began does not know kept folders, so it does
  not keep or list them.
- A completed restore that could not clear its own set-aside folder (its warnings say so) leaves it
  to the next restore, which keeps it instead of clearing it.
- A takeover still clears `.restore-done-*`, which can hold the replaced catalog when the earlier
  kill came after the swap and before the journal said completed.
- Kept archives are not shown in Settings → Backups.

## Installer

- install.sh is over 5,000 lines; the agent subsystem and the Tailscale code are the candidates
  to move into files of their own.
- Adopting an empty hand-made volume on Docker Desktop fails: Docker gives an empty volume the
  image's owner on its first mount, before the installer prepares it.
- `exec` into a running app has no timeout: a hung app hangs `status` and the commands that hold
  the lock (`stop` always works); a frozen app makes `status` take about 25 s.
- Records written before `image_from` refuse `start` when the image is pruned, and print
  `docker pull IMAGE, then start` (right for the registry, wrong for a side-loaded install).
- `uninstall --delete-data` does not mention agent files in other accounts
  (`agent remove NAME --purge` removes them).
- Pre-release installs are refused and moved by backup and restore (deployment.md §2, step 0a),
  never updated in place.
- `AR_MAKE` stays set for the rest of the command once an update's gate sets it, so later one-off
  containers in that run may make the volume or network.
- The `PUID=0` note's volume form (`docker run --rm -v VOL:/w --entrypoint chown IMAGE …`) has no
  `--user 0`, so it fails where the image does not run as root.
- On an exit-76 refusal that the journal does not explain, the helper says "status says how it
  is" and no longer shows the app's raw stderr; the app's own reason is not shown.
- `update --finish` at step start does not write `image_from`; a same-version update with a bundle
  over a registry install keeps `registry`.
- A newer bundle over a side-loaded install whose image is gone is refused also when setup is not
  finished (no catalog, so no backup is needed); `--no-backup` is the way on.
- An interrupted `compose up` is told apart by Compose's exit status (129, 130, 143); the
  shell's own trap normally answers first.
- The blocked-address page does not point at `accession hosts add`.

## Guards without a test of their own

- The engine clause in `vol_ours`; old records taken as registry installs; `J_FILE` (the
  journal asked with the new version's compose file); the CLI-side `op_mismatch` check; the hex
  check on `origins` keys.

## Wording

- The new-secret note after a rollback prints with no agents.
- "update installs the newest release" is said on side-loaded installs too.
- `uninstall` names one leftover image after a rollback.
- The `readyz` log hint is printed while the image is missing.
- Sizes round up.
- The status header shows the wrong version during an unfinished rollback.

## Tests and tools

- `test_mcp_writes` can hit a ReadTimeout under load (`backend/tests/live_http.py` dumps the
  thread stacks when it does).
- Docker Desktop reports "bind source path does not exist" after a directory is deleted and made
  again while a container used it.
