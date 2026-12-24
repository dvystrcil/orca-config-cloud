# orca-config-cloud (prototype)

Keep OrcaSlicer user presets (filament, process and machine) in a git repository on your own
server, not in OrcaCloud or Bambu's cloud. Each machine runs a small sync command. Every
change becomes a commit, so every old version of every preset can be read back. Conflicts
are settled per preset, and both versions are always kept.

Status: a prototype. It has been tested on copies of a real Orca user folder (about 70
presets) and has a full unit test suite, but it has not been used day to day yet. Use it on a
copy first (section 3).

**Requirements:** Linux, Python 3 (standard library only), the `git` CLI, and OrcaSlicer
(flatpak or native; checked against 2.5.3, and any version that keeps presets as
`user/<folder>/<type>/<name>.json` plus `.info` should work). Any git server you can push to over SSH (or a
bare repo on a shared disk) works as the store.

## 1. How Orca's own cloud sync works (upstream v2.5.3, read from source)

Everything below was read from `OrcaSlicer/OrcaSlicer` tag `v2.5.3` (commit `40c05129f5`).
Paths are relative to that tree. Nothing came from the closed Bambu network plugin: the
OrcaCloud path is entirely in Orca's open (AGPL-3.0) source.

**Which service.** Since 2.4.0, user presets sync to **OrcaCloud**, Orca's own service, not
Bambu's. `create_agent_from_config` always creates the Orca cloud agent as the primary
provider (`src/slic3r/Utils/NetworkAgentFactory.cpp:208-235`). The Bambu agent (`BBLCloudServiceAgent`,
which wraps the closed plugin) is only added when `cloud_providers` contains `bbl`. All the preset sync code is in
`src/slic3r/Utils/OrcaCloudServiceAgent.cpp`, which was introduced in v2.4.0. The client
shows a notice to users upgrading from before 2.4.0 that syncing moved off Bambu Cloud
(`src/slic3r/GUI/GUI_App.cpp:1158`).

**Endpoints** (`OrcaCloudServiceAgent.cpp:89-122`):

| Purpose | Request |
|---|---|
| health (no auth) | `GET {api}/api/v1/health` |
| pull changes | `GET {api}/api/v1/sync/pull[?cursor=<next_cursor>]`, 410 = cursor too old, full resync (`:1431-1502`) |
| create / update | `POST {api}/api/v1/sync/push` body `{id, name, content, original_updated_time?}` (`:1504-1595`) |
| overwrite after conflict | `POST {api}/api/v1/sync/force-push` |
| delete | `DELETE {api}/api/v1/sync/delete?resource=profiles&id=<uuid>` (`:1402-1426`) |
| subscribed bundles | `GET {api}/api/v1/subscriptions` (expects `{"data":[...]}`, `:3269-3320`) |
| login page (WebView) | `{cloud}/orcaslicer-login` (`:3084-3091`) |
| tokens | `POST {auth}/auth/v1/token?grant_type=pkce` / `?grant_type=refresh_token`, `POST {auth}/auth/v1/logout` (`OrcaCloudServiceAgent.hpp:55-61`, `.cpp:715-754`, `:2005-2060`) |

Defaults: `api.orcaslicer.com`, `auth.orcaslicer.com`, `cloud.orcaslicer.com`, and a
Supabase publishable key sent as the `apikey` header.

**Auth.** Supabase GoTrue with PKCE. The login WebView asks the app for
`get_login_cmd` (`src/slic3r/GUI/WebUserLoginDialog.cpp:369`). The agent answers with the PKCE
challenge, state and a `http://localhost:41172/callback` redirect (`build_login_cmd`, `:901-944`).
The page posts back `user_login` with either `{code, state}`, which is exchanged with the code
verifier at `/auth/v1/token?grant_type=pkce` (`:715-754`, `:768-788`), or with the tokens
themselves (flat `access_token`/`user_id`, `:790-796`). After that, requests carry
`Authorization: Bearer <JWT>` and `apikey`. The token is refreshed 15 minutes before the
JWT `exp` (`:1845-1870`, `:1943-1972`). The refresh token is kept in the OS secret store or
an encrypted file (`persist_user_secret`).

**What triggers a sync** (`src/slic3r/GUI/GUI_App.cpp`):
- At startup, `start_sync_user_preset()` runs, but only if `sync_user_preset == "true"`
  (`:1118-1129`). That option defaults to false (`src/libslic3r/AppConfig.cpp:584-585`).
- The function returns immediately in **stealth mode** (`:7997-8000`), and logging in is
  blocked in stealth mode too (`:5555-5566`).
- The sync thread pulls once (`get_setting_list2` and then `reload_settings`). After that, every 60 s
  (`tick_tock % 120` at 500 ms, `:8128`) it pushes each user preset with `sync_preset()`
  (`:7541-7694`), processes queued deletes, and syncs subscribed bundles.
- Only the values that differ from the parent system preset are uploaded
  (`get_differed_values_to_update`). Payloads are limited to 1 MB.
- Conflicts use optimistic concurrency on `updated_time`. A 409 response carries
  `code` -1 (newer in the cloud), -2 (duplicate id/name) or -3 (deleted in the cloud), and
  the GUI offers Pull or Force-push (`:5886-6070`).

**Files on disk.** Presets are stored as `user/<preset_folder>/{filament,process,machine}/<name>.json`.
`preset_folder` is empty, which means `default`, when logged out (`src/libslic3r/PresetBundle.cpp:898-902`).
After login it becomes the cloud `user_id`, and existing `default` presets can be copied
there (`GUI_App.cpp:7286-7461`). Each preset has a `<name>.info` next to it, written by
`Preset::save_info` (`src/libslic3r/Preset.cpp:734-758`). Its fields are `sync_info`
(`create`/`update`/`delete`/`hold`), `user_id`, `setting_id` (the cloud profile id: a
UUIDv5 of `user_id/name`, `OrcaCloudServiceAgent.cpp:555-571`), `base_id` (the setting_id
of the system parent) and `updated_time` (the cloud's OCC timestamp). The cursor is stored
in `user/<user_id>/sync_state`. Every preset file write takes `flock(<data_dir>/user.lock)`
(`Preset.cpp:146-149`, `src/libslic3r/InstanceLock.cpp:32-54`). That lock is held only for a few
milliseconds around each read or write, so it does **not** show whether Orca is running.

**Is the server configurable? Yes, without a source patch.** `configure_urls()`
(`OrcaCloudServiceAgent.cpp:573-600`, called from `NetworkAgentFactory.cpp:225`) reads the
AppConfig keys **`orca_api_url`, `orca_auth_url`, `orca_cloud_url`, `orca_pub_key`**.
These are plain keys in the `app` section of `OrcaSlicer.conf`. There is no environment
variable for them; the only env var is `ORCA_LOOPBACK_PORT` for the login callback port.

## 2. The choice: B, an Orca-independent preset sync to a git store you own

Option A, using Orca's own sync, is **feasible without patching Orca**: run a compatible
server and set the four `orca_*_url` keys. This project does not do that, for these reasons:

1. **It needs stealth mode off.** Cloud sync and login are both gated on it (above), and
   many users run with `stealth_mode = true`. Turning it off also turns on Orca's other calls home: the
   preset/version updater runs on startup when stealth is off (`GUI_App.cpp:1135-1144`).
   That works against the point of the exercise.
2. **The server would include an auth server.** It needs a GoTrue-compatible PKCE token
   endpoint with rotating refresh tokens, JWTs and a login web page shown inside Orca. That is
   security-sensitive code to own, for a single user.
3. **The protocol is young and changing.** It was added in 2.4.0 (2026), and the 409 codes,
   bundles and plugins endpoints all moved between 2.4 and 2.5. A private server would have
   to follow every Orca release. A logged-in session also calls `/api/v1/subscriptions`,
   `/api/v1/plugins/*`, `/api/v1/printers` and the web-session handoff, so those would need
   stubs too.
4. **OrcaCloud keeps no history.** It is last-writer-wins with a Force-push button. The
   goal here is owning your presets, and a git store adds full history on top.

Option B works today with stealth mode on, logged out, on `user/default`, and on any Orca
version that keeps the `.json`/`.info` layout. A remains a documented phase 2 (section 7).

```mermaid
flowchart LR
  subgraph laptop
    O1[OrcaSlicer<br/>user/default/*.json+.info] <-- "scan (any time)<br/>write (only when Orca closed,<br/>under user.lock)" --> S1[orca-config-cloud sync]
  end
  subgraph desktop
    O2[OrcaSlicer] <--> S2[orca-config-cloud sync]
  end
  S1 <-- "git fetch / push<br/>(never force)" --> G[(git store on own server<br/>presets/type/name.json+.info<br/>one commit per sync)]
  S2 <--> G
```

### What is synced
- **Synced:** `user/<folder>/{filament,process,machine}/<name>.json`, copied byte for byte,
  plus the **portable** part of each `.info`, which is `base_id` only. `user_id`,
  `setting_id`, `sync_info` and `updated_time` are per-account cloud bookkeeping, so they
  are never copied between machines. On write, the local machine's own values are kept.
- **Not synced:** `OrcaSlicer.conf` (rewritten constantly), `system/` vendor libraries,
  caches, logs, `user_backup-*`, bundle folders (`_local/`), hidden and temp files, and
  Syncthing `*.sync-conflict-*` files. The Syncthing leftovers are listed in the output
  instead.

### Sync rules (per preset; `orca_config_cloud/plan.py`)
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

### Safety while Orca is running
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

### How the running-Orca check decides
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

### Moving to another store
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

## 3. Running it against a copy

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

### Tests
`python3 -m unittest` runs **236 tests, all passing** (70 for the sync tool, the rest for the server in section 7, including its mirror push, `presets/` files and theme import). They cover `.info` parsing and
rendering, scanning, conflict copies, the planner (every row of the table above, plus a
"nothing is ever lost" property), the git store (round trip, history, deletes, race
detection, portable `.info` only), the local writer (flock wait and timeout,
compare-and-swap, backups, no temp files left behind), the running-Orca check (fake `/proc`
trees with a host Orca, a container Orca behind another root, two at once, unreadable and
not-yet-attributable processes), the stored store URL (mismatch refused, switch to an empty,
moved, older, unrelated or unreachable store), end-to-end two-machine sync (including the
Orca-is-open deferral and a switch that must delete nothing), and the CLI (including refusing
the live dir, tested under a fake `$HOME`). Each of the main safety rules was checked by mutating it out; all 8 mutants
were caught. The
running-Orca check and the store-URL rules were checked the same way: 10 mutants, all caught.
The server's rules were mutated too: 21 mutants. 7 survived at first, and each of those now has a test that
catches it. They were: dropping `updated_time` from stored content, the JWT signature check, the refresh grace
cut-off, the vendor-scoped parent lookup, string-vector serialization, HTML escaping and the cross-site check.

## 4. Running it for real (a sketch)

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

## 5. Don't sync the whole Orca folder with a file-sync tool

Pointing Syncthing (or a similar tool) at the whole Orca data folder produces large numbers
of `*.sync-conflict-*` files, nearly all in `system/` (Orca's vendor libraries, which every
machine rewrites itself) and in `OrcaSlicer.conf`. This tool syncs only `user/` presets and
never `OrcaSlicer.conf` or `system/`, so it avoids that whole class of conflicts. Leftover
Syncthing conflict files in `user/` are listed by `status`, never synced.

## 6. Open design questions

1. Should conflict copies be named by the *detecting* device (current behaviour, so
   `"(conflict desktop …)"` holds the other machine's version), or by the machine whose edit
   lost? The latter needs a device id in the store.
2. ~~Is option A worth building?~~ Yes: the owner chose it on 2026-12-06. See section 7.

## 7. Phase 2: the server for Orca's own sync, with a web UI (option A)

`python3 -m orca_config_cloud serve` is a server that OrcaSlicer's built-in sync (section 1)
talks to as if it were OrcaCloud. It also serves a web UI that shows two things Orca can't:
**the history of every preset**, and **only the settings a preset changes from its system parent**.
Tracked in https://github.com/dvystrcil/orca-config-cloud/issues/5.

```mermaid
flowchart LR
  O[OrcaSlicer 2.5.3<br/>stealth mode off] -- "login, sync push/pull/delete<br/>(orca_*_url in OrcaSlicer.conf)" --> S[orca-config-cloud serve]
  B[Browser] -- "history, diff, revert,<br/>overrides (Basic auth)" --> S
  S --> G[(git store<br/>profiles/type/name.json<br/>one commit per change)]
  P[resources/profiles<br/>from the OrcaSlicer tag] -. "parent values" .-> S
```

### What it implements
- The sync protocol in section 1: `pull` with a cursor, `push` and `force-push` with
  optimistic concurrency on `updated_time` and the 409 codes -1/-2/-3, and `delete`. Every
  write is one git commit. The timestamps come from one store-wide clock that never repeats,
  so two writes in the same second can't hide behind a cursor.
- Login as GoTrue does it. `/orcaslicer-login` gets the PKCE challenge from the app, checks the
  username and password, and hands the app a one-time code. The app exchanges the code for a
  session at `/auth/v1/token?grant_type=pkce`. Access tokens are HS256 JWTs that last 1 hour.
  Refresh tokens rotate, and for 60 s a spent one returns the same successor, because two Orca
  instances can race to refresh. They are kept in a state file outside git. The password never
  reaches the app.
- Empty answers for the parts of OrcaCloud it does not offer: bundle subscriptions, plugins
  and cloud printers. Orca's in-app cloud pane (`/auth/handoff`) gets a short page that
  links to the preset browser.
- The web UI:
  - `/` lists presets by type, with how many settings each one changes.
  - `/preset?id=` shows a preset's overrides and its history, with a diff of any two versions
    and a "Revert to this" button.
  - `/diff` compares two presets.

  A revert writes the old version as a new commit with a new `updated_time`, so Orca pulls it
  like any other change.
  - `/themes` imports VS Code colour themes (next section).
  - Every page has the theme menu and an octocat link to this repo at the top right. The
    octocat takes the theme's text colours.

### Themes
The menu at the top right of every page offers **Auto** (follows the system's light/dark
setting), **Light**, **Dark** and the imported themes. ☾/☀ flips between light and dark. The
pick is kept in the browser (`localStorage`), so each browser has its own. It works the way
[fc-viewer](https://github.com/dvystrcil/fc-viewer)'s theme menu does, and the import code is
ported from it.

**Import VS Code theme…** opens `/themes`. Give it a registry id or link:

- `<publisher>.<extension>`, e.g. `dracula-theme.theme-dracula`
- a [vscodethemes.com](https://vscodethemes.com) link: `https://vscodethemes.com/e/<publisher>.<extension>/<theme-slug>`
- a Marketplace link: `https://marketplace.visualstudio.com/items?itemName=<publisher>.<extension>`
- an Open VSX link: `https://open-vsx.org/extension/<publisher>/<extension>`

If the extension has several themes, a page lists them and you pick one (a vscodethemes.com
link preselects its theme). The theme is stored as plain JSON in
`<state-dir>/themes/<id>.json`, never in the git store, and works offline after that.
`/themes` lists the stored themes, with **Use** and **Delete**. At most 50 are kept.

The **server** downloads the extension (`orca_config_cloud/themeimport.py`), so it needs
outbound HTTPS to the registries. It does not use a proxy. Safeguards:

- **Fetch:** https only, to `open-vsx.org`, `openvsx.eclipsecontent.org`,
  `marketplace.visualstudio.com` and `*.gallery.vsassets.io`. Every redirect is checked
  against the same list. Up to 5 redirects, a 20 s socket timeout, 60 s for the whole download,
  and 30 MB at most, counted while reading and again after gunzip.
- **Unpack:** the `.vsix` is read as a zip in memory, never extracted to disk. Only
  `extension/package.json`, the files `contributes.themes` lists and their `include` chain
  are read (8 files deep at most, no loops). Paths that leave `extension/` are refused.
  Each member is capped at 4 MB, whatever its zip header claims.
- **Parse:** the JSON is parsed and nothing else. No code from the extension runs. Only
  `colors` values that are `#rgb`, `#rgba`, `#rrggbb` or `#rrggbbaa` are kept.
- **Render:** the server maps the colours onto the page's CSS variables
  (`orca_config_cloud/themes.py`) and writes each one as a `#rrggbb` it computed itself. Names
  are HTML-escaped. A theme file edited by hand can't put anything else into the page.
- Import and delete are form posts with the same Basic auth and the same cross-site check
  as Revert. The Content-Security-Policy is unchanged: the pick is applied by inline script
  and inline CSS, which it already allowed, and nothing is fetched by the browser.

| VS Code key | Used for |
|---|---|
| `editor.background` | the page background (`--bg`) |
| `editor.foreground` (else `foreground`) | text (`--fg`) |
| `descriptionForeground` | secondary text (`--muted`) |
| `panel.border` | rules (`--line`) |
| `button.background`, `focusBorder`, `textLink.foreground` | the accent, used for focus outlines (`--accent`): the first with a contrast of 3:1 or more against the background |
| `textLink.foreground` | links (`--link`), if its contrast is 3:1 or more against the background; else the accent |
| `diffEditor.insertedTextBackground` / `removedTextBackground` (else the gutter colours) | added / removed rows (`--add`, `--del`) |
| `editorGutter.modifiedBackground` | changed rows (`--chg`) |

The accent and link rules are those of [theme-guide](https://github.com/dvystrcil/theme-guide)
(`docs/roles.md`). The built-in themes set no `--link`: their links use the accent.

Translucent colours are flattened over the background. Any missing key falls back to the
built-in Light or Dark, chosen by the theme's `type`. The tests map
`tests/fixtures/themes/harbour-night.color-theme.jsonc` end to end.

### Why a separate store layout, and how `presets/` is kept up to date
Orca syncs only the values that differ from the parent, each serialized as Orca's config
string (`"210,215"`, not `["210", "215"]`). The server stores them exactly as sent, as
`profiles/<filament|process|machine>/<name>.json` with the id and the times, so what it hands
back is byte-for-byte what it got.

The `presets/` tree written by the sync tool (section 2) holds whole files in Orca's on-disk
form. vt350's `platform/parts/import_presets.py` reads it. So each server commit that writes,
renames or deletes a profile also writes, moves or deletes `presets/<type>/<name>.json` and
its `.info`, in the same commit (`orca_config_cloud/ondisk.py`). The file is what OrcaSlicer
2.5.3 itself writes when it pulls that profile:
- `load_user_preset` lays the content over the parent, and `Preset::save` writes the options
  that differ from it, plus the extruder variant keys.
- `save_to_json` writes vectors as lists and unescapes strings. It sorts the keys, indents with
  one tab and adds `"from": "User"`.
- `inherits` is rewritten to the parent's current name, and `base_id` comes from the parent if
  the content has none.

The `.info` holds only `base_id = <id>`, as the sync tool wrote it.

Which options are lists comes from `orca_config_cloud/option_types.json`. It is generated from
`src/libslic3r/PrintConfig.cpp` at the tag you run:

    git -C OrcaSlicer show v2.5.3:src/libslic3r/PrintConfig.cpp > /tmp/PrintConfig.cpp
    python3 tools/gen_option_types.py /tmp/PrintConfig.cpp > orca_config_cloud/option_types.json

Without `--profiles-dir`, or when the parent can't be found even by `base_id`, the file is
written from the content alone. Values equal to the parent are then not dropped, and
`inherits` stays as sent. Orca itself would skip such a preset, but vt350 still sees it. A
name that can't be a file name (it holds a `/`) gets no `presets/` file, and a warning is
logged. Files seeded from the sync tool's history stay as they were until the server writes
that preset. The first write replaces the file at the same path.

Checked on 2026-12-06 against the owner's real presets, read-only. Each of the 11 presets
OrcaSlicer 2.5.x had saved was serialized back into cloud content and rendered. 9 came out
byte-for-byte identical. The other 2 differ only because their parent was removed upstream.
Their old files still name it, and the render re-parents them as Orca does on load. A store
written this way also passed vt350's `import_presets.py`, with the private print-host keys
blanked.

### The overrides view needs JSON system profiles
The flatpak ships each vendor's system presets as a binary `<Vendor>.opc` cache, which this does
not read. Point `--profiles-dir` at `resources/profiles` from the OrcaSlicer source tag you run,
for example:

    git -C OrcaSlicer archive v2.5.3 resources/profiles | tar -x -C /srv/orca-v2.5.3

The server refuses a directory with no JSON presets in it rather than show every parent as
missing. Parents are found inside the vendor first (each vendor has its own
`fdm_filament_common`), then anywhere. Old names are followed through `renamed_from`.
Upstream sometimes removes a parent and leaves no alias. Orca 2.5.3 (`find_preset2`) then
maps a name with `Generic` in it to the library preset `Generic <material> @System`, and so
does this. Failing that, the preset's `base_id` (the `setting_id` of the parent it was made
from) finds it. 38 of the owner's presets inherit `Elegoo Generic PLA` or `Elegoo Generic PETG`,
which upstream removed in commit `5c29ec73ee`. Orca loaded them and pushed them under
`Generic PLA @System` and `Generic PETG @System`. A parent that still can't be found is shown
as such.

### Running it

    python3 -m orca_config_cloud hash-password            # prompts twice; prints a pbkdf2 hash
    cat > users.json <<'JSON'
    {"users": [{"username": "me", "password_hash": "<the hash>", "display_name": "Me"}]}
    JSON
    python3 -m orca_config_cloud serve --listen 127.0.0.1:8080 --store /srv/orca/store.git \
        --users users.json --profiles-dir /srv/orca-v2.5.3/resources/profiles

Each user can also have an optional `"email"`. It is where a password-reset link goes, when
reset by email is on (next sections but one). Only the admin sets it, in the users file; users
can't change it themselves.

Then, with OrcaSlicer closed, set these in `OrcaSlicer.conf` → `"app"`. Use the same base URL
for all three: `orca_api_url`, `orca_auth_url` and `orca_cloud_url`. Also set
`"stealth_mode": false` and `"sync_user_preset": true`. Start Orca and log in.

### Changing a password (`set-password`)

    python3 -m orca_config_cloud set-password me --users users.json --state-dir /srv/orca/state
    kubectl exec -it deploy/orca-config-cloud -- python3 -m orca_config_cloud set-password me
    docker compose exec orca-config-cloud python3 -m orca_config_cloud set-password me

It asks for the new password twice (or reads one line with `--stdin`). It refuses a username
that is not in the users file: it never adds a user. In the container, `--users` and
`--state-dir` come from `ORCA_CLOUD_USERS` and `ORCA_CLOUD_STATE_DIR`, so only the username is
needed. Use the Deployment or service name that your setup has.

The users file is a read-only mounted secret, so the new hash goes to
`<state-dir>/passwords.json` (mode 0600, written to a temp file and then renamed):

    {"version": 1, "users": {"me": {"password_hash": "pbkdf2_sha256$...", "set_at": 1800000000,
                                    "base": "<sha256 of the users-file hash it replaced>"}}}

- The running server sees the change without a restart: it re-reads the file when it changes.
- The user is signed out everywhere. Refresh tokens issued before `set_at` are refused and
  dropped, and so are access tokens with an older `iat`. Every OrcaSlicer signs in again.
  (`set_at` is whole seconds, so a token issued in that same second still works.)
- The users file still wins when you change it. An entry counts only while `base` matches the
  user's current hash there. Put a new hash in the users file and restart: that is the forced
  reset, and the old entry is dropped on the next write.

### Password reset by email (`--smtp-host`)

    python3 -m orca_config_cloud serve ... --smtp-host smtp.example.com --smtp-port 587 \
        --smtp-user orca@example.com --smtp-password-file /etc/orca/smtp-password \
        --mail-from orca@example.com --public-url https://orca.example.com

With `--smtp-host` set, users who have an `"email"` in the users file can reset a forgotten
password themselves. Without it, reset by email is off: the links below are not shown,
`/forgot` and `/reset` answer 404, and only the admin can reset (`set-password`). `serve` logs
`password reset by email: on` or `off` at start.

```mermaid
sequenceDiagram
  participant U as User (Orca WebView or browser)
  participant S as orca-config-cloud
  participant M as SMTP relay
  U->>S: POST /forgot (username)
  S-->>U: 200 "If that account has an email address, a link is on its way." (always)
  S->>S: background thread: find user, store sha256(token), expires in 30 min
  S->>M: PUBLIC_URL/reset?token=...
  M-->>U: email
  U->>S: GET /reset?token=...
  S-->>U: form: new password, twice
  U->>S: POST /reset (token, password x2)
  S->>S: spend the token; write passwords.json; sign the user out everywhere
  S-->>U: "Password changed. Sign in again in OrcaSlicer."
```

- **Where the links are:** "Forgot password?" under the Sign in button on `/orcaslicer-login`
  (the page OrcaSlicer opens to log in), on the web UI's 401 page (the browser shows it when you
  cancel its password prompt), and in every web UI page footer. `/forgot` asks for a username
  only.
- **The same answer for everyone:** `/forgot` always answers "If that account has an email
  address, a link is on its way.", with the same status. That is true for a known user, an
  unknown one, and one without an email. The lookup and the mail run on a background thread,
  so the response time is the same too.
- **The link** is `--public-url` + `/reset?token=...`. It is never built from the request's
  `Host` header, which a client controls. The token is 32 random bytes. Only its sha256 is
  stored, under `reset_tokens` in `<state-dir>/auth-state.json`, so it survives a restart.
- **One use, 30 minutes.** The first POST to `/reset` spends the token, right or wrong. The page
  checks that the two passwords match and are not empty before it sends, so a typo costs no
  link. A new request replaces the user's older link. Any password change (a reset, or
  `set-password` from another process) makes the user's links stop working.
- **A reset is a password change** (previous section): the hash goes to `passwords.json`, and
  every OrcaSlicer of that user signs in again. A later edit of the users file still wins.
- **Pages:** `/reset` sends `Referrer-Policy: no-referrer`, so the token in its URL is never
  sent on to another site. The request log never has query strings, so it has no tokens. Both
  forms refuse cross-site posts.
- **Mail:** standard-library `smtplib`. Port 465 is implicit TLS; any other port must offer
  STARTTLS. The relay's certificate is checked. The password is read once at start from
  `--smtp-password-file`, a mounted file; there is no setting for the value itself. A send
  that fails is logged with its error type only: no address and no token. The user sees the
  same answer as always.
- **Rate limits** (next to the login limits, in "Security notes" below): `/forgot` 10 per IP per
  hour and 3 per username per hour; `POST /reset` 10 per IP per 15 minutes.
- `--smtp-host` without `--public-url` or `--mail-from`, an unreadable password file, or a
  `--public-url` that is not `http(s)://host`, makes `serve` exit with status 2.

### Mirroring the store (`--mirror`)

    python3 -m orca_config_cloud serve ... --mirror ssh://git@nas/srv/git/orca-presets.git \
        --mirror-ssh-key /etc/orca/ssh/id_ed25519 --mirror-known-hosts /etc/orca/ssh/known_hosts

With `--mirror URL`, every store commit (a push, delete or revert) is pushed to the mirror's
`main` by a background thread (`orca_config_cloud/mirror.py`):
- The sync request never waits for the push and never fails because of it.
- A failed push is logged as a warning and tried again on the next write. The server also
  pushes once at startup, so a restart retries anything left over.
- The mirror is never force-pushed. If its `main` has commits the store lacks, the push is
  rejected and logged at ERROR as `MIRROR DIVERGED`. Every later write logs it again until
  someone reconciles the mirror by hand.
- Seeding: if `--store` has no `main` yet, the server first fetches the mirror's `main` into
  it. Its commits then sit on top of the mirror's history (for example, the sync tool's
  `presets/` history), so every push is a fast-forward. If the store is empty and the mirror
  can't be read, `serve` exits with status 2. Starting a fresh history would make every later
  push a non-fast-forward. An empty mirror (no `main`) starts an empty store.
- SSH: `--mirror-ssh-key` and `--mirror-known-hosts` make git run
  `ssh -o BatchMode=yes -i KEY -o IdentitiesOnly=yes -o UserKnownHostsFile=FILE -o StrictHostKeyChecking=yes`.
  Without them, git uses `GIT_SSH_COMMAND` or ssh's own defaults.

### Container image

`Dockerfile` builds a small non-root image (python:3.15-alpine, git, OpenSSH client; about
95 MB). It is meant for a Kubernetes Deployment; the deploy repo builds it from a release tag
vX.Y.Z.
- **OrcaSlicer's system profiles are baked in.** The first stage fetches `resources/profiles`
  at `ORCA_TAG` (v2.5.3) from github.com/OrcaSlicer/OrcaSlicer (formerly SoftFever). The
  fetch is a blobless sparse clone. The build fails unless the tag is still the pinned
  `ORCA_SHA` (`40c05129f5...`). Only the JSON files are kept, under `/opt/orca-profiles`.
  When the owner's Orca moves to a new version, bump both build args and regenerate
  `option_types.json` (above).
- **uid/gid 10001**, with a passwd entry: ssh will not run for a uid it can't look up.
- **Read-only root filesystem.** Everything is written under `/data` (a volume) and `/tmp`
  (`HOME`; mount an emptyDir).
- **Settings** are `ORCA_CLOUD_*` environment variables, one per `serve` flag (`serve --help`).
  A flag wins over its variable. The image sets these:

  | Variable | Image default | What it is |
  |---|---|---|
  | `ORCA_CLOUD_LISTEN` | `0.0.0.0:8080` | address and port |
  | `ORCA_CLOUD_STORE` | `/data/store.git` | the git store (PVC); created, or seeded from the mirror |
  | `ORCA_CLOUD_STATE_DIR` | `/data/state` | refresh tokens, changed passwords (`passwords.json`) and imported web UI themes (`themes/`); also the token key, unless the next row is set |
  | `ORCA_CLOUD_JWT_SECRET_FILE` | unset | a mounted file with the token signing key, 64+ hex digits (`openssl rand -hex 32`); read, never written |
  | `ORCA_CLOUD_USERS` | `/etc/orca-config-cloud/users.json` | mount it (hashes from `hash-password`) |
  | `ORCA_CLOUD_PROFILES_DIR` | `/opt/orca-profiles` | baked in |
  | `ORCA_CLOUD_MIRROR` | unset | e.g. `ssh://git@nas/srv/git/orca-presets.git` |
  | `ORCA_CLOUD_MIRROR_SSH_KEY` | unset | mounted private key |
  | `ORCA_CLOUD_MIRROR_KNOWN_HOSTS` | unset | mounted known_hosts with the NAS host key |
  | `ORCA_CLOUD_TRUSTED_PROXIES` | unset (0) | proxy hops in front of the server (gateway, Caddy); client IP for rate limits comes from `X-Forwarded-For` |
  | `ORCA_CLOUD_SMTP_HOST` | unset | SMTP relay for password-reset mail; unset = reset by email is off |
  | `ORCA_CLOUD_SMTP_PORT` | `587` | 587 = STARTTLS, 465 = implicit TLS |
  | `ORCA_CLOUD_SMTP_USER` | unset | SMTP login, if the relay needs one |
  | `ORCA_CLOUD_SMTP_PASSWORD_FILE` | unset | a mounted file with the SMTP password; never the value in the environment |
  | `ORCA_CLOUD_MAIL_FROM` | unset | `From:` of reset mail; required with `ORCA_CLOUD_SMTP_HOST` |
  | `ORCA_CLOUD_PUBLIC_URL` | unset | e.g. `https://orca.example.com`; the reset link starts with it; required with `ORCA_CLOUD_SMTP_HOST` |

  Mount the key from a Secret with `defaultMode: 0440` and `fsGroup: 10001`. The files are then
  owned by root and readable by group 10001. ssh accepts that. It refuses a key that the
  running uid owns, if group or others can read it.
- **SIGTERM** stops the server cleanly. It waits up to 30 s for a pending mirror push, so
  `docker stop` and pod termination exit 0.
- `HEALTHCHECK` and probes: `GET /api/v1/health` gives `{"status": "ok"}` with no auth.

Check a built image the way a pod runs it: read-only root, no capabilities, a volume, and mounted
secrets. Docker is the only requirement.

    docker build -t orca-config-cloud:smoke .
    contrib/docker-smoke.sh orca-config-cloud:smoke     # prints SMOKE-OK last

The script checks uid 10001, health, a PKCE login and a push through the API. Then it checks
that the push wrote `profiles/` and an Orca-form `presets/` file, resolved against the baked-in
profiles. It also checks that the commit reached a mirror, that ssh can run, and that the
container exits 0 on `docker stop`. This repo's CI runner has no Docker (`test.yml`). The deploy
repo's build job runs this script before it pushes an image, as fc-viewer-deploy does.

Security notes:
- The web UI uses HTTP Basic auth with the same users, so serve it over HTTPS outside localhost.
  The client sets `tls_verify(true)`, so an HTTPS URL needs a certificate it trusts.
- Cross-site form posts are refused.
- Theme import makes the server fetch from the extension registries (section 7, Themes), so
  it needs outbound HTTPS to them.
- Wrong passwords are rate limited, in memory (one replica; counts reset on restart). The
  limit covers OrcaSlicer's login and the web UI's Basic auth together. Only failures count,
  so a signed-in browser is never throttled.
  - 10 failures per client IP per 15 minutes, and 50 per account per hour from any IP.
  - Over the limit, the server answers 429 with `Retry-After`, even for the right password.
    The answer is the same for every username, known or not.
  - Behind a proxy, set `ORCA_CLOUD_TRUSTED_PROXIES` to the number of proxy hops. The client
    IP then comes from `X-Forwarded-For`. Unset, every client shares the proxy's address, and
    `X-Forwarded-For` is ignored, so it cannot be forged.
- Password reset by email (when it is on) is rate limited the same way: `/forgot` 10 per IP
  per hour and 3 per username per hour, `POST /reset` 10 per IP per 15 minutes. The 429 is the
  same for every username.

### Not yet done
- (Done: AC5 passed on 2026-12-06. A real OrcaSlicer 2.5.3, run on a copy of the owner's config,
  logged in, refreshed its token on restart, and migrated and pushed 67 of 68 presets with
  0 errors. An edit in Orca came back as a commit. A UI revert was pulled back into Orca on the
  next start. The preset that did not migrate is named `Elegoo Rapid PETG`. That name is a
  `renamed_from` alias of the system preset `Elegoo Rapid PETG @System`, so Orca does not load
  it as a user preset, with or without this server. Renaming the preset fixes it.)
- Deployment: a container and an HTTPS hostname (#9).
- Moving over from the timer-based sync. After login Orca moves presets from
  `user/default` to `user/<user_id>`, so stop the timer first: one writer per store.
- Bundles (sharing a set of presets) and a link to Moonraker print history.

## 8. Run it yourself with Docker Compose

`contrib/compose/` runs the server for you and your friends on one host with Docker Compose.
It holds `compose.yaml`, a `Caddyfile` for HTTPS, and two examples: `users.json.example` and
`.env.example`.

- **orca-config-cloud** is built from a release tag of this repo (`build:` in `compose.yaml`).
  It runs as uid 10001 on a read-only root. The store and login state live in the named volume
  `occ-data`. Port 8080 is published on 127.0.0.1 only.
- **caddy** is optional (`--profile https`). It serves `https://$OCC_DOMAIN` on ports 80 and 443
  and gets a Let's Encrypt certificate by itself.

OrcaSlicer checks the server's certificate (`tls_verify(true)`), and it has no setting to trust
an extra CA for its cloud. So Orca needs an HTTPS URL with a certificate that its OS already
trusts. Plain `http://127.0.0.1:8080` is only for a quick check and for a reverse proxy you
already run on the same host.

### Quick install

`contrib/compose/install.sh` does the steps below for you, on Linux or macOS. On Windows, run it
in WSL2 with Docker Desktop. It needs Docker with the Compose v2 plugin, and git. It does not
use sudo.

1. Download the script. Read it before you run it:

       curl -fsSLO https://raw.githubusercontent.com/dvystrcil/orca-config-cloud/main/contrib/compose/install.sh
       less install.sh

2. Run it. It asks for a user name and a password (typed twice):

       bash install.sh --domain orca.example.com

   It clones the repo at a release tag into `./orca-config-cloud`, writes `users.json` (and
   `.env` for `--domain`), builds the image and runs `docker compose --profile https up -d`.
   It waits until the server is healthy.
   Without `--domain`, only the server starts, on `http://127.0.0.1:8080`.

3. Follow the "Connect OrcaSlicer" steps that the script prints at the end. They have your
   server URL filled in, and they are the same as "Point OrcaSlicer at it" below. The script
   also saves them in `CONNECT-ORCASLICER.txt` in the install folder. To print them again:

       bash install.sh --print-orca-config

Run it again at any time. It keeps an existing `users.json` and `.env`. Use `--add-user` to add
a user (it restarts the server), or `--force` to replace them (a `.bak` copy is kept).
For a run with no prompts, give `--user NAME` and the password on stdin (`--password-stdin`) or
in `OCC_PASSWORD`. Give `--email ADDRESS` (or `OCC_EMAIL`) to put the user's email address in
`users.json`, for "Forgot password?" (see "Password reset by email" below).
`bash install.sh --help` lists every option.

`users.json` is mode 0644, because the server runs as uid 10001 and must read it. The script
makes the install folder mode 0700 instead, so other users of the host can't read the hashes.

### Steps

To do it by hand: you need Docker with the Compose plugin, a DNS name for the host (here `orca.example.com`),
and ports 80 and 443 open to the internet for the certificate.

1. Get the files and go to the compose folder:

       git clone https://github.com/dvystrcil/orca-config-cloud.git
       cd orca-config-cloud/contrib/compose

2. Make the users file. Run `hash-password` once per user; it asks for the password twice and prints a hash:

       cp users.json.example users.json
       docker compose run --rm orca-config-cloud hash-password

   The first run builds the image, which takes a few minutes. Put each hash in `users.json`:

       {"users": [
         {"username": "me", "password_hash": "pbkdf2_sha256$600000$...", "display_name": "Me"},
         {"username": "friend", "password_hash": "pbkdf2_sha256$600000$...", "display_name": "Friend"}
       ]}

   Keep the file readable by uid 10001 (mode 0644 is enough). The server reads it at start, so
   restart the server after a change: `docker compose restart orca-config-cloud`.
   To change a password later without editing this file, run
   `docker compose exec orca-config-cloud python3 -m orca_config_cloud set-password me`
   (section 7, "Changing a password").
3. Set your domain:

       cp .env.example .env      # then set OCC_DOMAIN=orca.example.com

4. Start the server and Caddy:

       docker compose --profile https up -d
       curl https://orca.example.com/api/v1/health      # {"status": "ok"}

   Without `--profile https` only the server starts, on `http://127.0.0.1:8080`.
5. Open `https://orca.example.com/` in a browser. It asks for a username and password (HTTP
   Basic auth, the users from `users.json`). It shows the presets and their history.

### Password reset by email (optional)

Off by default: then only you can reset a password (`set-password`, step 2 above). To let users
reset their own (section 7, "Password reset by email"), you need an SMTP relay or a mail provider
account that can send for a `From:` address you own.

1. Give each user an `"email"` in `users.json`, e.g.
   `{"username": "friend", "password_hash": "...", "display_name": "Friend", "email": "friend@example.com"}`.
   With install.sh, give `--email` together with `--add-user` (or `--force`).
2. Put the SMTP password in a file next to `compose.yaml`, readable by uid 10001. Paste the
   password, press Enter, then Ctrl-D (so it is not in your shell history):

       (umask 077; cat > smtp_password)
       sudo chown 10001:10001 smtp_password && sudo chmod 0400 smtp_password

3. In `compose.yaml`, remove the `#` in front of the `ORCA_CLOUD_SMTP_*`, `ORCA_CLOUD_MAIL_FROM`
   and `ORCA_CLOUD_PUBLIC_URL` lines, and in front of `environment:`. Set your values.
   Also uncomment `secrets:` with `- smtp_password` in the service, and the `smtp_password:`
   entry under the top-level `secrets:`. With Caddy in front, also set
   `ORCA_CLOUD_TRUSTED_PROXIES: 1`, so the rate limits see each client and not Caddy.
4. Restart: `docker compose --profile https up -d`. The log must show
   `password reset by email: on` (`docker compose logs orca-config-cloud`).
5. Check it: open `https://orca.example.com/forgot`, type your user name, and open the link in
   the mail.

### Point OrcaSlicer at it

Orca keeps its settings in `OrcaSlicer.conf`, in its configuration folder. Orca opens that
folder from **Help → Show Configuration Folder**. The usual places are:

| Orca build | Configuration folder |
|---|---|
| Linux flatpak | `~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/` |
| Linux AppImage | `~/.config/OrcaSlicer/` |
| Windows | `%APPDATA%\OrcaSlicer\` |
| macOS | `~/Library/Application Support/OrcaSlicer/` |

A portable install with a `data_dir` folder next to the program uses that folder instead.

CAUTION: Close OrcaSlicer before you edit the file. Orca writes `OrcaSlicer.conf` while it
runs and when it closes, so it can overwrite your edit.

1. Close OrcaSlicer.
2. Make a backup copy: `cp OrcaSlicer.conf OrcaSlicer.conf.bak`.
3. In the `"app"` section, set these keys. Use the same base URL for all three URLs, with no
   trailing slash:

       "orca_api_url": "https://orca.example.com",
       "orca_auth_url": "https://orca.example.com",
       "orca_cloud_url": "https://orca.example.com",
       "stealth_mode": false,
       "sync_user_preset": true,

   Keep the JSON valid: a comma after each key except the last one in the section.
4. Start OrcaSlicer and log in with a username and password from `users.json`.

Orca syncs only when stealth mode is off and `sync_user_preset` is true (section 1). Turning
stealth mode off also turns on Orca's other calls to the internet, such as its preset updater.

On the first login, Orca moves from `user/default` to a folder for your account, and it can
copy your existing presets there (section 1). It then pushes them to the server. In a test
with a real OrcaSlicer 2.5.3, 67 of 68 presets moved over (section 7, "Not yet done").

To go back, close Orca and restore `OrcaSlicer.conf.bak`.

### Backups

The store is a git repository in the `occ-data` volume, with one commit per change. Copy it out
as a git bundle, then clone the bundle wherever you keep backups:

    docker compose exec -T orca-config-cloud git --git-dir /data/store.git bundle create - --all > orca-store.bundle
    git clone --mirror orca-store.bundle orca-store.git

For a copy after every change, set `ORCA_CLOUD_MIRROR` (a git remote, for example a bare repo
on a NAS over ssh). See the commented lines in `compose.yaml` and "Mirroring the store" in
section 7. The login state in `/data/state` needs little backup: without it, everyone logs in
again. The one exception is `passwords.json` there. Without it, passwords changed with
`set-password` go back to the hashes in `users.json`.

WARNING: `docker compose down -v` deletes the `occ-data` volume, and with it the store. Use
`docker compose down` without `-v` to stop the server and keep the data.

### Upgrading

1. Change the tag in the `build:` line of `compose.yaml`, for example `#v0.3.0` to the new
   release (`gh release list --repo dvystrcil/orca-config-cloud`).
2. Rebuild and restart:

       docker compose build --pull
       docker compose --profile https up -d

To build from your clone instead of a tag, use `build: ../..` in `compose.yaml` and run
`git pull` before you rebuild.

### Other ways to get a certificate

The Caddy service needs a public DNS name and ports 80 and 443 open to the internet. If the
server is on a LAN only, these can work instead. None of them was tested with this setup.

- **DNS challenge.** Let's Encrypt checks a DNS TXT record instead of connecting to the host,
  so the host can stay private. Caddy needs a plugin for your DNS provider (`caddy-dns/...`),
  which the official image does not include. You build your own Caddy image with `xcaddy`.
- **Tailscale.** If every machine that runs Orca is on your tailnet, `tailscale cert` gives the
  host a publicly trusted certificate for its `*.ts.net` name. Caddy can also get one from
  `tailscaled` by itself.
- **Your own CA or a self-signed certificate.** Not tested. Orca has no setting for a cloud
  CA. Which certificates it trusts depends on how it was built: at v2.5.3, a static Linux
  build reads `SSL_CERT_FILE` or a distro CA bundle (`src/slic3r/Utils/Http.cpp:51-93`). What
  the flatpak, Windows and macOS builds use was not checked. Do not count on it.

Tested on 2026-12-06 on one Linux host with Docker 29 and Compose 2.40, with no Orca: built the
image from the `v0.2.0` tag and from a clone; ran `hash-password` with and without
`--stdin`; checked health, a PKCE login and a push through the API, the web UI with Basic auth,
and a backup bundle; then checked that the store was still there after `down` and `up`. Caddy
was tested with `OCC_DOMAIN=localhost` only, which uses Caddy's own CA, not Let's Encrypt.
Through Caddy it served health, the web UI and the login page, redirected HTTP to HTTPS, and
let the same-origin check refuse a cross-site POST. `tests/test_compose.py` checks the compose
file in CI. Where `docker compose` is installed, it also runs `docker compose config`.

`install.sh` was tested on 2026-12-07 on the same kind of host, building from a local checkout
(`--src`) with no domain: install, health, the web UI with Basic auth, `--add-user` (both users
could log in after the restart) and a re-run that kept `users.json`. The `--domain` path and the
clone of a release tag were not run against real Docker. `tests/test_install_script.py` runs the
script in CI with stub `docker` and `git` commands.

## Licence

orca-config-cloud is released under the [MIT License](LICENSE).

It has no third-party Python dependencies: it uses the Python standard library and runs the
`git` command-line tool (GPL-2.0) as a separate program, which places no licence terms on
this code. It contains no OrcaSlicer code. The OrcaSlicer source files and line numbers cited
above (AGPL-3.0) were read to document the file formats and protocol, not copied.

The theme import and colour mapping (`themeimport.py`, `themes.py`) are ported from
[fc-viewer](https://github.com/dvystrcil/fc-viewer) (MIT, same author). The octocat at the top
right of every web UI page (the link to this repo) is the one from
[github-corners](https://github.com/tholman/github-corners) by Tim Holman, MIT, turned upright,
with its wave on hover, as fc-viewer has it. It's inlined in `orca_config_cloud/web.py`.
