# The server: reference

What `python3 -m orca_config_cloud serve` does, and its settings. To install it, read the
[README](../README.md).

`python3 -m orca_config_cloud serve` is a server that OrcaSlicer's built-in sync ([how that works](design.md))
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

## What it implements
- [Orca's sync protocol](design.md): `pull` with a cursor, `push` and `force-push` with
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
  - `/themes` imports VS Code colour themes ([Themes](#themes)).
  - Every page has the theme menu and an octocat link to this repo at the top right. The
    octocat takes the theme's text colours.

## Themes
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

## The overrides view needs JSON system profiles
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

## Running it

    python3 -m orca_config_cloud hash-password            # prompts twice; prints a pbkdf2 hash
    cat > users.json <<'JSON'
    {"users": [{"username": "me", "password_hash": "<the hash>", "display_name": "Me"}]}
    JSON
    python3 -m orca_config_cloud serve --listen 127.0.0.1:8080 --store /srv/orca/store.git \
        --users users.json --profiles-dir /srv/orca-v2.5.3/resources/profiles

Each user can also have an optional `"email"`. It is where a password-reset link goes, when
reset by email is on ([Password reset by email](#password-reset-by-email---smtp-host)). Only the admin sets it, in the users file; users
can't change it themselves.

Then, with OrcaSlicer closed, set these in `OrcaSlicer.conf` → `"app"`. Use the same base URL
for all three: `orca_api_url`, `orca_auth_url` and `orca_cloud_url`. Also set
`"stealth_mode": false` and `"sync_user_preset": true`. Start Orca and log in.

## Changing a password (`set-password`)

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

## Password reset by email (`--smtp-host`)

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
  (the page OrcaSlicer opens to log in), and on the web UI's 401 page (the browser shows it when
  you cancel its password prompt). Pages you see when signed in have no such link. `/forgot` asks
  for a username only.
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
- **A reset is a password change** ([Changing a password](#changing-a-password-set-password)): the hash goes to `passwords.json`, and
  every OrcaSlicer of that user signs in again. A later edit of the users file still wins.
- **Pages:** both pages send `Referrer-Policy: same-origin`, so the token in the URL of `/reset`
  is never sent on to another site. (With `no-referrer`, browsers post the forms with
  `Origin: null`, which the server refuses.) The request log never has query strings, so it has
  no tokens. Both forms refuse cross-site posts.
- **Mail:** standard-library `smtplib`. Port 465 is implicit TLS; any other port must offer
  STARTTLS. The relay's certificate is checked. The password is read once at start from
  `--smtp-password-file`, a mounted file; there is no setting for the value itself. A send
  that fails is logged with its error type only: no address and no token. The user sees the
  same answer as always.
- **Rate limits** (next to the login limits, in [Security notes](#security-notes)): `/forgot` 10 per IP per
  hour and 3 per username per hour; `POST /reset` 10 per IP per 15 minutes.
- `--smtp-host` without `--public-url` or `--mail-from`, an unreadable password file, or a
  `--public-url` that is not `http(s)://host`, makes `serve` exit with status 2.

## Mirroring the store (`--mirror`)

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

## Container image

`Dockerfile` builds a small non-root image (python:3.15-alpine, git, OpenSSH client; about
95 MB). It is meant for a Kubernetes Deployment; the deploy repo builds it from a release tag
vX.Y.Z.
- **OrcaSlicer's system profiles are baked in.** The first stage fetches `resources/profiles`
  at `ORCA_TAG` (v2.5.3) from github.com/OrcaSlicer/OrcaSlicer (formerly SoftFever). The
  fetch is a blobless sparse clone. The build fails unless the tag is still the pinned
  `ORCA_SHA` (`40c05129f5...`). Only the JSON files are kept, under `/opt/orca-profiles`.
  When the owner's Orca moves to a new version, bump both build args and regenerate
  `option_types.json` ([design notes](design.md)).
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

## Security notes

- The web UI uses HTTP Basic auth with the same users, so serve it over HTTPS outside localhost.
  The client sets `tls_verify(true)`, so an HTTPS URL needs a certificate it trusts.
- Cross-site form posts are refused.
- Theme import makes the server fetch from the extension registries ([Themes](#themes)), so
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
