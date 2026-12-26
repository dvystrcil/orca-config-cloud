# The git-only `sync` command

A small command that each machine runs to sync its OrcaSlicer preset files with a git repository.
It needs no server program and no login, and it works with OrcaSlicer's stealth mode on. For most
people the [server](../README.md) is easier: OrcaSlicer syncs with it by itself.

**Do not use both on the same store and user folder.** One writer per store: if you move to the
server, stop the timer first. After you log in, Orca moves your presets from `user/default` to
`user/<user_id>`.

(flatpak or native; checked against 2.5.3, and any version that keeps presets as
`user/<folder>/<type>/<name>.json` plus `.info` should work). Any git server you can push to over SSH (or a
bare repo on a shared disk) works as the store.

Status: tested on copies of a real Orca user folder (about 70 presets), with a full unit test
suite. It has not been used day to day. Use it on a copy first
([Running it against a copy](#running-it-against-a-copy)).

## What is synced
- **Synced:** `user/<folder>/{filament,process,machine}/<name>.json`, copied byte for byte,
  plus the **portable** part of each `.info`, which is `base_id` only. `user_id`,
  `setting_id`, `sync_info` and `updated_time` are per-account cloud bookkeeping, so they
  are never copied between machines. On write, the local machine's own values are kept.
- **Not synced:** `OrcaSlicer.conf` (rewritten constantly), `system/` vendor libraries,
  caches, logs, `user_backup-*`, bundle folders (`_local/`), hidden and temp files, and
  Syncthing `*.sync-conflict-*` files. The Syncthing leftovers are listed in the output
  instead.

## Sync rules (per preset; `orca_config_cloud/plan.py`)
A three-way comparison of *base* (what this machine last synced, `state/base.json`),
*local* and *store*:

| local vs base | store vs base | result |
|---|---|---|
| changed | same | push to store |
| same | changed | write locally (when Orca is closed) |
| changed | changed, equal | nothing to do |
| changed | changed, different | **conflict, keep both**: this machine's version keeps the name, and the store's version is kept as `<name> (conflict <device> <UTC stamp>)` on both sides |
| deleted | same | delete in the store (the history keeps it) |
| same | deleted | delete locally (a backup copy is kept) |
| deleted | edited | the edit wins, nothing is dropped |
| edited | deleted | the edit wins |

## Safety while Orca is running
- Reading (scan and push) is safe at any time. Orca writes atomically
  (`write_file_atomically`), and the scan takes `user.lock`.
- **Incoming changes are written only when no OrcaSlicer is using this `--orca-dir`.** Orca
  keeps presets in memory and would overwrite an external write with its stale copy on the
  next save. When it is using the dir, incoming changes are reported as `waiting`, and their
  base is not moved, so they are applied on a later sync and are never mistaken for a local
  delete. See [How the running-Orca check decides](#how-the-running-orca-check-decides).
- Writes happen under Orca's own `flock(user.lock)`, use a temp file and rename, check
  that the file still has the content the plan was made from (otherwise the preset is
  skipped until the next run), and copy the old version to `state/backups/<time>/` first.
- The store is never force-pushed. If another machine pushed in between, the sync fetches
  and plans again, up to 3 times.
- `--target-is-copy` (no process check) is refused for the live Orca folders
  (`~/.var/app/com.orcaslicer.OrcaSlicer`, `~/.config/OrcaSlicer`).
- The store URL is recorded on the first sync. A different `--remote` later is an error, not
  a silent switch (see [Moving to another store](#moving-to-another-store)).

## How the running-Orca check decides
Several OrcaSlicers can run on one machine, for example the flatpak on the desktop and
another in a container with its own data dir. Only the one using `--orca-dir` matters
(`orca_pids_using()` in `orca_config_cloud/local.py`):

1. Find OrcaSlicer processes by `argv[0]` in `/proc/*/cmdline` (`orca-slicer`,
   `OrcaSlicer`, `OrcaSlicer_*`). The flatpak shows up as `/app/bin/orca-slicer`, a container
   as for example `/opt/orcaslicer/bin/orca-slicer`.
2. For each one, read where it is working: its cwd (Orca sets it to `<data dir>/log`) and
   its open files (`log/debug_*.log`, `cache/*.lock`), from `/proc/<pid>/cwd` and
   `/proc/<pid>/fd/*`.
3. Those paths are as the process sees them, inside its own mount namespace (`/config/...`
   in a container). Each path and its parent folders are looked up through
   `/proc/<pid>/root/<path>`, which leads into that namespace, and compared with
   `--orca-dir` by device and inode number. Bind mounts keep both, so the flatpak's or
   container's view of a folder matches the host's.
4. A match means that Orca is using this dir: incoming writes wait.

It errs towards "running", because a wrong "not running" lets Orca overwrite synced files
while a wrong "running" only delays them. An Orca process still counts as using the dir
when its `/proc/<pid>/cwd` or `fd/` can't be read (another user's process), or when none
of its open paths is inside any Orca data dir (a folder with `OrcaSlicer.conf`), for
example in the first moments after start. If `--orca-dir` itself can't be read, every
Orca counts.

## Moving to another store
`<state-dir>/store.git` records the store URL on the first sync. If a later run is given a
different `--remote`, it stops with exit code 2 and names both URLs, rather than syncing
with a store you did not name. To move this machine to a new store, run once:

```sh
python3 -m orca_config_cloud sync --switch-remote --remote ssh://new-host/path/presets.git
```

and then update `ORCA_CONFIG_CLOUD_REMOTE` in `sync.env` if the timer uses it. Before
recording the new URL, `--switch-remote` checks that:
- the new store can be fetched, and
- it is empty, or its history shares a commit with the old store's.

An unreachable or unrelated store is refused and nothing is changed. If the new store
doesn't contain everything this machine last synced (it is empty, or an older or diverged
copy), `base.json` is set aside as `base.json.before-switch-<time>`. The next sync then
deletes nothing: presets only on this machine are pushed, presets only in the store are
pulled, and differing versions are kept as conflicts. `--switch-remote` is only accepted
by `sync`; `status` never changes anything.

## Running it against a copy

```bash
SCRATCH=$(mktemp -d)
cp -a ~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer "$SCRATCH/laptop"   # read-only use of the real dir
git init -q --bare -b main "$SCRATCH/store.git"                                   # stand-in for the server
mkdir -p "$SCRATCH/desktop/user/default"

cd orca-config-cloud   # this repo
COMMON="--remote $SCRATCH/store.git --target-is-copy"
python3 -m orca_config_cloud status --orca-dir "$SCRATCH/laptop"  --state-dir "$SCRATCH/st-l" --device laptop  $COMMON
python3 -m orca_config_cloud sync   --orca-dir "$SCRATCH/laptop"  --state-dir "$SCRATCH/st-l" --device laptop  $COMMON
python3 -m orca_config_cloud sync   --orca-dir "$SCRATCH/desktop" --state-dir "$SCRATCH/st-d" --device desktop $COMMON
python3 -m orca_config_cloud log "filament/<preset name>" --orca-dir "$SCRATCH/laptop" --state-dir "$SCRATCH/st-l" --remote "$SCRATCH/store.git"
```

`--user-folder` defaults to `preset_folder` from `OrcaSlicer.conf` (`default` here).
`--device` defaults to the hostname. `--state-dir` defaults to `~/.local/state/orca-config-cloud`.

For a native (non-flatpak) install, copy `~/.config/OrcaSlicer` instead.

### What has been checked (on copies only)
- A real user folder of 68 presets (filament, process and machine). The first sync pushed
  all 68 in 0.3 s. A second "machine" then pulled all 68, and its `.json` files were
  byte-identical (`diff -rq`).
- Simulated round: conflicting `filament_flow_ratio` edits to one filament on both
  machines, a process edit on one and a machine-preset delete on the other. Result: the
  conflict was kept as both versions on both machines, the edit and the delete propagated,
  a backup of the deleted preset was kept, and both machines then reported `in sync`.
- With the real Orca running (pid seen in `/proc`), a sync **without** `--target-is-copy`
  reported the incoming preset as `waiting` and wrote nothing.
- With the flatpak Orca and a container Orca (its own mount namespace and data dir) both
  running, the check gave each one to its own dir only: the flatpak dir showed the flatpak
  pid, the container's data dir on the host showed the container pid, and a scratch copy
  showed none. A sync of the copy without `--target-is-copy` pulled the incoming preset;
  the previous `/proc/*/cmdline`-only check had reported it as `waiting`.
- Afterwards, the live `user/` folder was still identical to the copy taken at the start.
- Not yet checked: a scheduled sync over SSH between two real machines over days of use.

## Running it for real (a sketch)

- **Store:** any git server reachable over SSH from your machines: a bare repo on a NAS or
  server (`git init --bare presets.git`), or a self-hosted Forgejo/Gitea if you want a web UI
  for browsing preset history. Keep the repo private: presets name your printers and hardware.
- **Client:** run `python3 -m orca_config_cloud sync --remote ssh://…` from a systemd
  **user** timer (below). It is safe while Orca is open. Incoming changes land on the first
  run after Orca closes.
- **Auth:** a per-machine SSH key with write access to that one repo. The key must work
  without a prompt (an agent or an unencrypted deploy key), because the timer runs
  unattended with `ssh -o BatchMode=yes`.

### Installing the timer

`contrib/` has a systemd user service and timer that sync every 15 minutes (and 2 minutes
after login), plus an example environment file:

```sh
mkdir -p ~/.config/orca-config-cloud ~/.config/systemd/user
cp contrib/sync.env.example ~/.config/orca-config-cloud/sync.env
$EDITOR ~/.config/orca-config-cloud/sync.env             # set ORCA_CONFIG_CLOUD_REMOTE
cp contrib/systemd/orca-config-cloud.{service,timer} ~/.config/systemd/user/
$EDITOR ~/.config/systemd/user/orca-config-cloud.service # set WorkingDirectory to this repo
systemctl --user daemon-reload
systemctl --user start orca-config-cloud.service         # one sync now, to check it works
journalctl --user -u orca-config-cloud -n 30
systemctl --user enable --now orca-config-cloud.timer
```

The service sets `GIT_SSH_COMMAND` so that an unreachable store fails within 10 s instead
of waiting on a password prompt. It has no `OnFailure=` alert on purpose: a laptop away
from home can't reach the store, and that is normal. Check `journalctl` or
`systemctl --user list-timers` to see when it last ran.

## Don't sync the whole Orca folder with a file-sync tool

Pointing Syncthing (or a similar tool) at the whole Orca data folder produces large numbers
of `*.sync-conflict-*` files, nearly all in `system/` (Orca's vendor libraries, which every
machine rewrites itself) and in `OrcaSlicer.conf`. This tool syncs only `user/` presets and
never `OrcaSlicer.conf` or `system/`, so it avoids that whole class of conflicts. Leftover
Syncthing conflict files in `user/` are listed by `status`, never synced.
