#!/usr/bin/env bash
# Install orca-config-cloud with Docker Compose: one command for README section 8,
# "Run it yourself with Docker Compose". For Linux and macOS (on Windows, run it in WSL2 with
# Docker Desktop). It needs docker with the Compose v2 plugin, and git. It does not use sudo.
#
#   ./install.sh                              # the server on http://127.0.0.1:8080
#   ./install.sh --domain orca.example.com    # plus Caddy: https://orca.example.com
#   ./install.sh --add-user --user friend     # another user, on an existing install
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

VERSION="v0.3.1"
REPO_URL="https://github.com/dvystrcil/orca-config-cloud.git"
IMAGE="orca-config-cloud:local"  # the image: name in compose.yaml
WAIT_TIMEOUT=300                  # seconds for the server to become healthy

usage() {
	cat <<EOF
Usage: install.sh [options]

Installs the orca-config-cloud server with Docker Compose (README section 8).

Options:
  --dir DIR          Install folder (default: ./orca-config-cloud). An existing install is reused.
  --version TAG      Release tag to clone (default: $VERSION).
  --src PATH         Use a local checkout of the repo instead of cloning, and build the image from it.
  --user NAME        User name (default: asked). Also OCC_USER.
  --password-stdin   Read the password from the first line of stdin (default: asked twice).
                     Also OCC_PASSWORD. There is no option to give it on the command line.
  --domain NAME      Serve https://NAME with Caddy and a Let's Encrypt certificate. NAME must
                     point at this host, with ports 80 and 443 open to the internet.
  --force            Replace an existing users.json (a copy goes to users.json.bak) and .env.
  --add-user         Add a user to an existing users.json, then restart the server.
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
password_stdin=false
domain=""
force=false
add_user=false

need_arg() {
	[ "$#" -ge 2 ] && [ -n "$2" ] || die "$1 needs a value (see --help)"
}

while [ "$#" -gt 0 ]; do
	case "$1" in
		--dir) need_arg "$@"; dir="$2"; shift 2 ;;
		--version) need_arg "$@"; version="$2"; shift 2 ;;
		--src) need_arg "$@"; src="$2"; shift 2 ;;
		--user) need_arg "$@"; user="$2"; shift 2 ;;
		--password-stdin) password_stdin=true; shift ;;
		--domain) need_arg "$@"; domain="$2"; shift 2 ;;
		--force) force=true; shift ;;
		--add-user) add_user=true; shift ;;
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
if [ -n "$src" ]; then
	[ -f "$src/contrib/compose/compose.yaml" ] || die "--src $src is not a checkout of orca-config-cloud"
	src="$(cd "$src" && pwd)"
fi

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
	entry="{\"username\": \"$user\", \"password_hash\": \"$hash\", \"display_name\": \"$user\"}"

	if $new_users; then
		[ ! -f users.json ] || cp users.json users.json.bak
		printf '{"users": [\n  %s\n]}\n' "$entry" >users.json.tmp
	else
		# Append before the closing "]" of the users list (the file ends with "]}" or "]" "}").
		content="$(cat users.json)"
		head_part="${content%]*}"
		tail_part="]${content##*]}"
		[ "${tail_part//[[:space:]]/}" = "]}" ] ||
			die "users.json does not end with ']}'; add '$user' by hand (README section 8)"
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

if [ -n "$domain" ]; then
	url="https://$domain"
	note="Check it: curl $url/api/v1/health"
else
	url="https://orca.example.com"
	note="OrcaSlicer needs HTTPS. Without --domain, the server is only on http://127.0.0.1:8080, for a
quick check (open it in a browser on this host) or for a reverse proxy you run here. Re-run with
--domain NAME to add Caddy, or put your proxy's HTTPS URL in place of $url below."
fi

cat <<EOF

orca-config-cloud is running.
  Server:  http://127.0.0.1:8080 (this host only)${domain:+
  HTTPS:   $url}
  Files:   $compose_dir
  Web UI:  log in with a user from users.json.

$note

Point OrcaSlicer at it (README section 8, "Point OrcaSlicer at it"):

CAUTION: Close OrcaSlicer before you edit OrcaSlicer.conf. Orca writes the file while it runs
and when it closes, so it can overwrite your edit.

1. Close OrcaSlicer.
2. Open its configuration folder (Help > Show Configuration Folder in Orca):
     Linux flatpak:   ~/.var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer/
     Linux AppImage:  ~/.config/OrcaSlicer/
     Windows:         %APPDATA%\\OrcaSlicer\\
     macOS:           ~/Library/Application Support/OrcaSlicer/
3. Make a backup copy: cp OrcaSlicer.conf OrcaSlicer.conf.bak
4. In the "app" section of OrcaSlicer.conf, set these keys (keep the JSON valid):
     "orca_api_url": "$url",
     "orca_auth_url": "$url",
     "orca_cloud_url": "$url",
     "stealth_mode": false,
     "sync_user_preset": true,
5. Start OrcaSlicer and log in with a user from users.json.

Add a user later:  $0 --dir $dir --add-user
Stop (keeps data): cd $compose_dir && docker compose ${profile_txt}down
EOF
