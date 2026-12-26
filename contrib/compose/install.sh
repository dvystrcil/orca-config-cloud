#!/usr/bin/env bash
# Install orca-config-cloud with Docker Compose: one command for the README
# section "Run it yourself with Docker Compose". For Linux and macOS (on Windows, run it in WSL2 with
# Docker Desktop). It needs docker with the Compose v2 plugin, and git. It does not use sudo.
#
#   ./install.sh                              # the server on http://127.0.0.1:8080
#   ./install.sh --domain orca.example.com    # plus Caddy: https://orca.example.com
#   ./install.sh --add-user --user friend     # another user, on an existing install
#   ./install.sh --add-user --user friend --email friend@example.com   # ... who can reset by email
#
# What it does: clones this repo at a release tag into ./orca-config-cloud, asks for a user name
# and a password, writes contrib/compose/users.json with the password hash, writes .env for
# --domain, then runs `docker compose up -d --build --wait`. Run it again at any time: it keeps
# an existing users.json and .env unless you give --force (or --add-user for users.json).
# It never runs `docker compose down -v`, which would delete the store.
#
# The password is read from the terminal (typed twice), from stdin (--password-stdin) or from
# the OCC_PASSWORD environment variable. It goes to `hash-password --stdin` in the image on
# stdin, never on a command line.

set -euo pipefail

VERSION="v0.4.0"
REPO_URL="https://github.com/dvystrcil/orca-config-cloud.git"
IMAGE="orca-config-cloud:local"  # the image: name in compose.yaml
WAIT_TIMEOUT=300                  # seconds for the server to become healthy

usage() {
	cat <<EOF
Usage: install.sh [options]

Installs the orca-config-cloud server with Docker Compose. The README explains each step.

Options:
  --dir DIR          Install folder (default: ./orca-config-cloud). An existing install is reused.
  --version TAG      Release tag to clone (default: $VERSION).
  --src PATH         Use a local checkout of the repo instead of cloning, and build the image from it.
  --user NAME        User name (default: asked). Also OCC_USER.
  --email ADDRESS    The user's email address, for "Forgot password?" (optional; needs the
                     ORCA_CLOUD_SMTP_* settings in compose.yaml). Also OCC_EMAIL.
  --password-stdin   Read the password from the first line of stdin (default: asked twice).
                     Also OCC_PASSWORD. There is no option to give it on the command line.
  --domain NAME      Serve https://NAME with Caddy and a Let's Encrypt certificate. NAME must
                     point at this host, with ports 80 and 443 open to the internet.
  --force            Replace an existing users.json (a copy goes to users.json.bak) and .env.
  --add-user         Add a user to an existing users.json, then restart the server.
  --print-orca-config
                     Print the OrcaSlicer.conf steps for an existing install again, and stop.
                     The install also writes them to CONNECT-ORCASLICER.txt in its folder.
  -h, --help         Show this help.
EOF
}

die() {
	printf 'install.sh: %s\n' "$*" >&2
	exit 1
}

say() {
	printf '==> %s\n' "$*" >&2
}

# --- options -------------------------------------------------------------------------------

dir="orca-config-cloud"
version="$VERSION"
src=""
user="${OCC_USER:-}"
email="${OCC_EMAIL:-}"
password_stdin=false
domain=""
force=false
add_user=false
print_orca_config=false

need_arg() {
	[ "$#" -ge 2 ] && [ -n "$2" ] || die "$1 needs a value (see --help)"
}

while [ "$#" -gt 0 ]; do
	case "$1" in
		--dir) need_arg "$@"; dir="$2"; shift 2 ;;
		--version) need_arg "$@"; version="$2"; shift 2 ;;
		--src) need_arg "$@"; src="$2"; shift 2 ;;
		--user) need_arg "$@"; user="$2"; shift 2 ;;
		--email) need_arg "$@"; email="$2"; shift 2 ;;
		--password-stdin) password_stdin=true; shift ;;
		--domain) need_arg "$@"; domain="$2"; shift 2 ;;
		--force) force=true; shift ;;
		--add-user) add_user=true; shift ;;
		--print-orca-config) print_orca_config=true; shift ;;
		-h | --help) usage; exit 0 ;;
		--password | --password=*) die "give the password on stdin (--password-stdin), in OCC_PASSWORD or at the prompt, never as an option" ;;
		*) die "unknown option: $1 (see --help)" ;;
	esac
done

if $force && $add_user; then
	die "--force and --add-user don't go together: --force replaces users.json, --add-user adds to it"
fi
if [ -n "$domain" ]; then
	# A bare DNS name: no scheme, port or path.
	re='^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$'
	[[ "$domain" =~ $re ]] ||
		die "--domain must be a DNS name such as orca.example.com, not '$domain'"
fi
check_user() {
	local re='^[A-Za-z0-9._@-]{1,64}$'
	[[ "$1" =~ $re ]] ||
		die "user names may use only letters, digits and . _ @ - (got '$1')"
}
if [ -n "$user" ]; then
	check_user "$user"
fi
if [ -n "$email" ]; then
	# Plain addresses only: it goes into users.json as is, so no quotes or backslashes.
	re='^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$'
	[[ "$email" =~ $re ]] ||
		die "--email must be an address such as me@example.com, not '$email'"
fi
if [ -n "$src" ]; then
	[ -f "$src/contrib/compose/compose.yaml" ] || die "--src $src is not a checkout of orca-config-cloud"
	src="$(cd "$src" && pwd)"
fi

# --- the OrcaSlicer steps ------------------------------------------------------------------

# Prints the "Connect OrcaSlicer" steps for QFS and then for stock OrcaSlicer, for server URL
# $1 and login user $2 (may be empty).
# The folders are Orca's default_data_dir() at v2.5.3 (README, "Stock OrcaSlicer").
connect_orca() {
	local url="$1" login="$2" note=""
	case "$url" in
		https://*) ;;
		*) note="
NOTE: $url is plain HTTP and works only for an OrcaSlicer on this machine (not tested
with Orca). OrcaSlicer on another machine needs HTTPS, because it checks the server's TLS
certificate. For that, run install.sh again with --domain NAME.
" ;;
	esac
	if [ -n "$login" ]; then
		login="the user '$login' and the password you just set"
	else
		login="a user name and password from users.json"
	fi
	cat <<EOF
Connect OrcaSlicer
==================

Server URL: $url
$note
Quality-First Slicer (QFS)
--------------------------

QFS (https://github.com/dvystrcil/OrcaSlicer) has a field for the server:

1. In Preferences, turn "Stealth mode" off and "Auto sync user presets" on.
2. Open the Login dialog.
3. Type $url in the "Server" field, then click "Use".
4. Log in with $login.
5. Check your presets in the web UI at $url/.

Stock OrcaSlicer
----------------

CAUTION: Close OrcaSlicer completely before you edit OrcaSlicer.conf. Orca writes the file
again when it closes, so an edit made while Orca runs is lost.

1. Close OrcaSlicer completely (quit it, do not only close the window).
2. Find OrcaSlicer.conf. In Orca, Help > Show Configuration Folder opens its folder:
     Linux (AppImage or package): ~/.config/OrcaSlicer/OrcaSlicer.conf
     Linux (flatpak):             ~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/OrcaSlicer.conf
     macOS:                       ~/Library/Application Support/OrcaSlicer/OrcaSlicer.conf
     Windows:                     %APPDATA%\\OrcaSlicer\\OrcaSlicer.conf
   A portable install with a data_dir folder next to the program uses that folder instead.
3. Make a backup copy of the file. In its folder:
     Linux and macOS:  cp OrcaSlicer.conf OrcaSlicer.conf.bak
     Windows:          copy OrcaSlicer.conf to OrcaSlicer.conf.bak in File Explorer
4. In the "app" section of OrcaSlicer.conf, set these keys. Replace each key that is there
   already, and add the ones that are not:

        "orca_api_url": "$url",
        "orca_auth_url": "$url",
        "orca_cloud_url": "$url",
        "stealth_mode": false,
        "sync_user_preset": true,

   Keep the JSON valid: a comma after each key except the last one in the section.
5. Start OrcaSlicer and log in with $login.
   On the first login, Orca moves to a folder for your account and can copy your local
   presets there. It then uploads them to the server. Check them in the web UI at $url/.
6. To undo: close OrcaSlicer completely, then restore the backup in the same folder:
     Linux and macOS:  cp OrcaSlicer.conf.bak OrcaSlicer.conf
     Windows:          copy OrcaSlicer.conf.bak over OrcaSlicer.conf in File Explorer
EOF
}

server_url() {
	if [ -n "$1" ]; then
		printf 'https://%s' "$1"
	else
		printf 'http://127.0.0.1:8080'
	fi
}

# --- prerequisites -------------------------------------------------------------------------

case "$dir" in
	/*) ;;
	*) dir="$PWD/$dir" ;;
esac
compose_dir="$dir/contrib/compose"
existing=false
if [ -f "$compose_dir/compose.yaml" ]; then
	existing=true
elif [ -e "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then
	die "$dir is not empty and is not an orca-config-cloud install: choose another folder with --dir"
fi

if $print_orca_config; then
	$existing || die "no install in $dir: give its folder with --dir"
	d=""
	if [ -f "$compose_dir/.env" ]; then
		d="$(sed -n 's/^OCC_DOMAIN=//p' "$compose_dir/.env" | tail -n 1)"
	fi
	connect_orca "$(server_url "$d")" ""
	exit 0
fi

command -v docker >/dev/null 2>&1 || die "docker is not installed: see https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 ||
	die "docker compose (the Compose v2 plugin) is not installed: see https://docs.docker.com/compose/install/"
if ! $existing && [ -z "$src" ]; then
	command -v git >/dev/null 2>&1 || die "git is not installed"
fi

# --- users and domain: decide everything before anything is written ---------------------

users_file="$compose_dir/users.json"
env_file="$compose_dir/.env"

new_users=false   # write users.json from scratch
if $add_user; then
	[ -f "$users_file" ] || die "--add-user needs an existing $users_file; run without --add-user first"
elif $force || [ ! -f "$users_file" ]; then
	new_users=true
fi

current_domain=""
if [ -f "$env_file" ]; then
	current_domain="$(sed -n 's/^OCC_DOMAIN=//p' "$env_file" | tail -n 1)"
fi
write_env=false
if [ -n "$domain" ] && [ "$domain" != "$current_domain" ]; then
	if [ -f "$env_file" ] && ! $force; then
		die "$env_file already sets OCC_DOMAIN=$current_domain; give --force to replace it with $domain"
	fi
	write_env=true
fi
[ -n "$domain" ] || domain="$current_domain"

if [ -n "$email" ] && ! $new_users && ! $add_user; then
	die "--email is for a user being written: give --add-user, or --force to replace users.json"
fi

password=""
if $new_users || $add_user; then
	if [ -z "$user" ]; then
		printf 'User name: ' >&2
		IFS= read -r user || die "no user name given"
		check_user "$user"
	fi
	if $add_user && grep -Eq "\"username\"[[:space:]]*:[[:space:]]*\"$user\"" "$users_file"; then
		die "user '$user' is already in $users_file"
	fi
	if [ -n "${OCC_PASSWORD:-}" ]; then
		password="$OCC_PASSWORD"
	elif $password_stdin; then
		IFS= read -r password || true
	else
		printf 'Password for %s: ' "$user" >&2
		IFS= read -rs password || true
		printf '\nPassword again: ' >&2
		IFS= read -rs again || true
		printf '\n' >&2
		[ "$password" = "$again" ] || die "the passwords do not match; nothing was changed"
		unset again
	fi
	[ -n "$password" ] || die "the password is empty; nothing was changed"
fi

# --- the compose files ---------------------------------------------------------------------

if $existing; then
	say "Using the existing install in $dir"
else
	mkdir -p "$dir"
	chmod 700 "$dir"  # users.json must be readable by the container's uid, so guard the folder
	if [ -n "$src" ]; then
		say "Copying the compose files from $src"
		mkdir -p "$compose_dir"
		cp "$src/contrib/compose/compose.yaml" "$src/contrib/compose/Caddyfile" \
			"$src/contrib/compose/.env.example" "$src/contrib/compose/users.json.example" "$compose_dir/"
	else
		say "Cloning orca-config-cloud $version into $dir"
		git clone --quiet --depth 1 --branch "$version" "$REPO_URL" "$dir"
		# The compose.yaml in a tag can name an older release: build the one that was cloned.
		sed "s|^\( *build: $REPO_URL#\).*|\1$version|" "$compose_dir/compose.yaml" >"$compose_dir/compose.yaml.tmp"
		mv "$compose_dir/compose.yaml.tmp" "$compose_dir/compose.yaml"
	fi
fi
if [ -n "$src" ]; then
	cat >"$compose_dir/compose.override.yaml" <<EOF
# Written by install.sh --src: build the image from a local checkout instead of a release tag.
# Delete this file to build from the tag in compose.yaml again.
services:
  orca-config-cloud:
    build: $src
EOF
fi
cd "$compose_dir"

# `docker compose`, with the https profile when there is a domain. (No arrays: macOS has bash 3.2,
# where an empty array trips `set -u`.)
dc() {
	if [ -n "$domain" ]; then
		docker compose --profile https "$@"
	else
		docker compose "$@"
	fi
}
profile_txt=""
[ -z "$domain" ] || profile_txt="--profile https "

if $write_env; then
	[ ! -f .env ] || cp .env .env.bak
	printf 'OCC_DOMAIN=%s\n' "$domain" >.env.tmp
	mv .env.tmp .env
	say "Wrote .env: OCC_DOMAIN=$domain"
fi

# --- users.json ----------------------------------------------------------------------------

users_changed=false
if [ -n "$password" ]; then
	say "Building the image (the first build takes a few minutes)"
	docker compose build orca-config-cloud
	hash="$(printf '%s\n' "$password" | docker run --rm -i "$IMAGE" hash-password --stdin)"
	unset password
	re='^pbkdf2_sha256[$][0-9]+[$][A-Za-z0-9+/=_-]+[$][A-Za-z0-9+/=_-]+$'
	[[ "$hash" =~ $re ]] ||
		die "hash-password printed something unexpected; nothing was changed"
	entry="{\"username\": \"$user\", \"password_hash\": \"$hash\", \"display_name\": \"$user\"${email:+, \"email\": \"$email\"}}"

	if $new_users; then
		[ ! -f users.json ] || cp users.json users.json.bak
		printf '{"users": [\n  %s\n]}\n' "$entry" >users.json.tmp
	else
		# Append before the closing "]" of the users list (the file ends with "]}" or "]" "}").
		content="$(cat users.json)"
		head_part="${content%]*}"
		tail_part="]${content##*]}"
		[ "${tail_part//[[:space:]]/}" = "]}" ] ||
			die "users.json does not end with ']}'; add '$user' by hand (README, \"Steps by hand\")"
		while :; do
			case "$head_part" in
				*[[:space:]]) head_part="${head_part%?}" ;;
				*) break ;;
			esac
		done
		case "$head_part" in
			*\[) sep="" ;;
			*) sep="," ;;
		esac
		printf '%s%s\n  %s\n]}\n' "$head_part" "$sep" "$entry" >users.json.tmp
	fi
	# Check the new file the way the server will read it, before it replaces the old one.
	docker run --rm -i --entrypoint python3 "$IMAGE" -c \
		'import json, sys; d = json.load(sys.stdin); assert all(u["username"] and u["password_hash"] for u in d["users"])' \
		<users.json.tmp >/dev/null || { rm -f users.json.tmp; die "the new users.json would not be valid JSON; nothing was changed"; }
	# 0644: the server runs as uid 10001 and must read it. The install folder is 0700.
	chmod 644 users.json.tmp
	mv users.json.tmp users.json
	users_changed=true
	say "Wrote users.json with user '$user'"
else
	say "Keeping the existing users.json (--add-user adds a user, --force replaces the file)"
fi

# --- start ---------------------------------------------------------------------------------

started() {
	"$@" || die "the server did not become healthy within ${WAIT_TIMEOUT}s. Look at the logs: cd $compose_dir && docker compose logs orca-config-cloud"
}
say "Starting (docker compose ${profile_txt}up -d --build --wait)"
started dc up -d --build --wait --wait-timeout "$WAIT_TIMEOUT"
if $existing && $users_changed; then
	# The server reads users.json at start only.
	say "Restarting the server to load the new users.json"
	docker compose restart orca-config-cloud
	started dc up -d --wait --wait-timeout "$WAIT_TIMEOUT"
fi

# --- what next -----------------------------------------------------------------------------

url="$(server_url "$domain")"
login_user=""
if $users_changed; then
	login_user="$user"
fi
connect_file="$dir/CONNECT-ORCASLICER.txt"
connect_orca "$url" "$login_user" >"$connect_file.tmp"
mv "$connect_file.tmp" "$connect_file"

cat <<EOF

orca-config-cloud is running.
  Server:  http://127.0.0.1:8080 (this host only)${domain:+
  HTTPS:   $url (check it: curl $url/api/v1/health)}
  Files:   $compose_dir
  Web UI:  $url/ (log in with a user from users.json)

EOF
cat "$connect_file"
cat <<EOF

These steps are saved in $connect_file.
Print them again:  $0 --dir $dir --print-orca-config
Add a user later:  $0 --dir $dir --add-user
Stop (keeps data): cd $compose_dir && docker compose ${profile_txt}down
EOF
