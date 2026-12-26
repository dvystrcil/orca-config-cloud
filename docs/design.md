# Design notes

How OrcaSlicer's own sync works, the two ways this project offers to keep presets on your own
server, and how the store is laid out. To install the server, read the [README](../README.md).

## How Orca's own cloud sync works (upstream v2.5.3, read from source)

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

## Two ways: Orca's own sync (A) and a separate git sync (B)

The project offers both. B, the `sync` command, came first. A, the server, followed on 2026-12-06
and is now the recommended way (see [what the server does](server.md)).

Option A, using Orca's own sync, is **feasible without patching Orca**: run a compatible
server and set the `orca_*_url` keys. These are its costs, and were the reasons to build B first:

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
   goal here is owning your presets, and a git store adds full history on top. (The server has the same git store, so this
   counts against OrcaCloud only, not against option A.)

Option B works today with stealth mode on, logged out, on `user/default`, and on any Orca
version that keeps the `.json`/`.info` layout. See [the git-only sync command](sync-command.md).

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

## Why a separate store layout, and how `presets/` is kept up to date
Orca syncs only the values that differ from the parent, each serialized as Orca's config
string (`"210,215"`, not `["210", "215"]`). The server stores them exactly as sent, as
`profiles/<filament|process|machine>/<name>.json` with the id and the times, so what it hands
back is byte-for-byte what it got.

The `presets/` tree written by the [sync tool](sync-command.md) holds whole files in Orca's on-disk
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

## Tests and mutation testing
`python3 -m unittest` runs the unit tests, for the sync tool and for the server (including its mirror push, `presets/` files, theme import, rate limits and password reset). They cover `.info` parsing and
rendering, scanning, conflict copies, the planner (every row of the [sync rules](sync-command.md#sync-rules-per-preset-orca_config_cloudplanpy) table, plus a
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

## First test with a real OrcaSlicer

On 2026-12-06 a real OrcaSlicer 2.5.3, run on a copy of the owner's config,
logged in, refreshed its token on restart, and migrated and pushed 67 of 68 presets with
0 errors. An edit in Orca came back as a commit. A UI revert was pulled back into Orca on the
next start. The preset that did not migrate is named `Elegoo Rapid PETG`. That name is a
`renamed_from` alias of the system preset `Elegoo Rapid PETG @System`, so Orca does not load
it as a user preset, with or without this server. Renaming the preset fixes it.

## Open design questions

1. Should conflict copies be named by the *detecting* device (current behaviour, so
   `"(conflict desktop …)"` holds the other machine's version), or by the machine whose edit
   lost? The latter needs a device id in the store.
2. ~~Is option A worth building?~~ Yes: the owner chose it on 2026-12-06. See [the server](server.md).

Not built: bundles (sharing a set of presets) and a link to Moonraker print history.
