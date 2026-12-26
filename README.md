# orca-config-cloud

Your own server for OrcaSlicer presets. OrcaSlicer and
[Quality-First Slicer (QFS)](https://github.com/dvystrcil/OrcaSlicer) sync your filament, process
and printer presets with it, in place of OrcaCloud. Every change is a commit in a git repository on
your server, so you can see, compare and restore every old version of a preset.

It is for people who print from more than one computer, or who want to own their presets, and who
have a machine that can run Docker. A few friends can share one server, each with a login.

**Install the server: this is the recommended way.**

```sh
curl -fsSLO https://raw.githubusercontent.com/dvystrcil/orca-config-cloud/main/contrib/compose/install.sh
less install.sh                              # read it before you run it
bash install.sh --domain orca.example.com    # needs a DNS name, and ports 80 and 443 open
```

- [Install steps](#8-run-it-yourself-with-docker-compose), then
  [connect QFS or OrcaSlicer](#connect-qfs-or-orcaslicer).
- No server? The [git-only `sync` command](docs/sync-command.md) syncs preset files through any
  git repository. It is less tested.
- [Server reference](docs/server.md): the web UI, every setting, password reset and mirroring.
- [Design notes](docs/design.md): how OrcaSlicer's own sync works, and why the store is git.

**Status (December 2026).** The author uses the server with QFS 2.5.4 for their own presets. It was
also tested with stock OrcaSlicer 2.5.3. Known limits:

- It replaces preset sync only. OrcaCloud's shared bundles, plugins and cloud printers show as empty.
- The install script's HTTPS part (Caddy with a Let's Encrypt certificate) has not been tested on a
  public domain. See [What was tested](#what-was-tested).
- Run one copy of the server. It keeps its login limits in memory and has one writer for the store.
- A new OrcaSlicer version can change the sync protocol. Update the server when you update OrcaSlicer.

<a id="8-run-it-yourself-with-docker-compose"></a>

## Run it yourself with Docker Compose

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
   server URL filled in, and they are the same as in
   [Connect QFS or OrcaSlicer](#connect-qfs-or-orcaslicer). The script
   also saves them in `CONNECT-ORCASLICER.txt` in the install folder. To print them again:

       bash install.sh --print-orca-config

Run it again at any time. It keeps an existing `users.json` and `.env`. Use `--add-user` to add
a user (it restarts the server), or `--force` to replace them (a `.bak` copy is kept).
For a run with no prompts, give `--user NAME` and the password on stdin (`--password-stdin`) or
in `OCC_PASSWORD`. Give `--email ADDRESS` (or `OCC_EMAIL`) to put the user's email address in
`users.json`, for "Forgot password?" (see [Password reset by email](#password-reset-by-email-optional)).
`bash install.sh --help` lists every option.

`users.json` is mode 0644, because the server runs as uid 10001 and must read it. The script
makes the install folder mode 0700 instead, so other users of the host can't read the hashes.

### Steps by hand

You need Docker with the Compose plugin, a DNS name for the host (here `orca.example.com`),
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
   ([more about it](docs/server.md#changing-a-password-set-password)).
3. Set your domain:

       cp .env.example .env      # then set OCC_DOMAIN=orca.example.com

4. Start the server and Caddy:

       docker compose --profile https up -d
       curl https://orca.example.com/api/v1/health      # {"status": "ok"}

   Without `--profile https` only the server starts, on `http://127.0.0.1:8080`.
5. Open `https://orca.example.com/` in a browser. It asks for a username and password (HTTP
   Basic auth, the users from `users.json`). It shows the presets and their history.

### Connect QFS or OrcaSlicer

Both check the server's certificate, so from another computer you need the `https://` address.

#### Quality-First Slicer (QFS)

1. In Preferences, turn **Stealth mode** off.
2. In Preferences, turn **Auto sync user presets** on.
3. Open the Login dialog.
4. Type your server's address in the **Server** field, for example `https://orca.example.com`.
5. Click **Use**. QFS loads the login page from your server.
6. Log in with a user name and password from `users.json`.

To go back to OrcaCloud, click **Reset to OrcaCloud** in the same dialog. QFS keeps its settings in
its own folder, `QualityFirstSlicer`, so stock OrcaSlicer on the same computer is not affected.

#### Stock OrcaSlicer

Stock OrcaSlicer has no field for the server, so you edit its settings file.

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

Orca syncs only when stealth mode is off and `sync_user_preset` is true. Turning
stealth mode off also turns on Orca's other calls to the internet, such as its preset updater.

On the first login, Orca moves from `user/default` to a folder for your account, and it can
copy your existing presets there. It then pushes them to the server. In a test
with a real OrcaSlicer 2.5.3, 67 of 68 presets moved over ([why one did not](docs/design.md#first-test-with-a-real-orcaslicer)).

To go back, close Orca and restore `OrcaSlicer.conf.bak`.

### Backups

The store is a git repository in the `occ-data` volume, with one commit per change. Copy it out
as a git bundle, then clone the bundle wherever you keep backups:

    docker compose exec -T orca-config-cloud git --git-dir /data/store.git bundle create - --all > orca-store.bundle
    git clone --mirror orca-store.bundle orca-store.git

For a copy after every change, set `ORCA_CLOUD_MIRROR` (a git remote, for example a bare repo
on a NAS over ssh). See the commented lines in `compose.yaml` and [Mirroring the store](docs/server.md#mirroring-the-store---mirror). The login state in `/data/state` needs little backup: without it, everyone logs in
again. The one exception is `passwords.json` there. Without it, passwords changed with
`set-password` go back to the hashes in `users.json`.

WARNING: `docker compose down -v` deletes the `occ-data` volume, and with it the store. Use
`docker compose down` without `-v` to stop the server and keep the data.

### Upgrading

1. Change the tag in the `build:` line of `compose.yaml`, for example `#v0.4.1` to the new
   release (`gh release list --repo dvystrcil/orca-config-cloud`).
2. Rebuild and restart:

       docker compose build --pull
       docker compose --profile https up -d

To build from your clone instead of a tag, use `build: ../..` in `compose.yaml` and run
`git pull` before you rebuild.

### Password reset by email (optional)

Off by default: then only you can reset a password (`set-password`, step 2 above). To let users
reset their own ([how it works](docs/server.md#password-reset-by-email---smtp-host)), you need an SMTP relay or a mail provider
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

### What was tested

On 2026-12-25, `install.sh` without `--domain` was run from an empty folder on one Linux host. It cloned
and built v0.4.0, and the server became healthy. The web UI login and `set-password` worked.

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
in the design notes (AGPL-3.0) were read to document the file formats and protocol, not copied.

The theme import and colour mapping (`themeimport.py`, `themes.py`) are ported from
[fc-viewer](https://github.com/dvystrcil/fc-viewer) (MIT, same author). The octocat at the top
right of every web UI page (the link to this repo) is the one from
[github-corners](https://github.com/tholman/github-corners) by Tim Holman, MIT, turned upright,
with its wave on hover, as fc-viewer has it. It's inlined in `orca_config_cloud/web.py`.
