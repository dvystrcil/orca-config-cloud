"""Command line: python3 -m orca_config_cloud {status,sync,log,serve,hash-password,set-password} ..."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import signal
import socket
import sys
from pathlib import Path

from .local import is_live_orca_dir, orca_pids_using
from .presets import find_sync_conflicts
from .store import StoreRemoteMismatch
from .sync import Machine, switch_remote, sync

FLATPAK_DATA_DIR = Path.home() / ".var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer"
DEFAULT_STATE_DIR = Path.home() / ".local/state/orca-config-cloud"


def user_folder_from_conf(data_dir) -> str:
    """Orca's active user preset folder: AppConfig "preset_folder", empty = "default"
    (PresetBundle.cpp:898-902 in v2.5.3)."""
    conf = Path(data_dir) / "OrcaSlicer.conf"
    try:
        folder = json.loads(conf.read_text()).get("app", {}).get("preset_folder", "")
    except (OSError, ValueError):
        folder = ""
    return folder or "default"


def _env(name, default=None, cast=None):
    """ORCA_CLOUD_<name> from the environment, or `default` if unset or empty."""
    v = os.environ.get(f"ORCA_CLOUD_{name}")
    if v in (None, ""):
        return default
    return cast(v) if cast else v


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="orca-config-cloud", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--orca-dir", type=Path, default=FLATPAK_DATA_DIR, help="Orca data dir (default: flatpak)")
    common.add_argument("--user-folder", help="user/<folder> to sync (default: from OrcaSlicer.conf)")
    common.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    common.add_argument("--remote", required=True, help="git URL of the self-hosted store")
    common.add_argument("--device", default=socket.gethostname())
    common.add_argument("--target-is-copy", action="store_true",
                        help="--orca-dir is a copy no OrcaSlicer is using: skip the running-Orca check "
                             "(refused for the live Orca dirs)")
    sub.add_parser("status", parents=[common], help="show what a sync would do (changes nothing)")
    sy = sub.add_parser("sync", parents=[common], help="sync presets with the store")
    sy.add_argument("--switch-remote", action="store_true",
                    help="move this machine to a new --remote: checks it can be fetched and is empty or "
                         "shares history with the old store, records it, then syncs")
    lg = sub.add_parser("log", parents=[common], help="history of one preset, e.g. 'filament/My PLA'")
    lg.add_argument("key")

    sv = sub.add_parser("serve", help="run the OrcaCloud-compatible server and web UI",
                        description="Each option can also be set by the environment variable named in "
                                    "its help (ORCA_CLOUD_*); a flag wins over the environment.")

    env = _env

    sv.add_argument("--listen", default=env("LISTEN", "127.0.0.1:8080"),
                    help="host:port (default 127.0.0.1:8080; ORCA_CLOUD_LISTEN)")
    sv.add_argument("--store", type=Path, default=env("STORE", cast=Path),
                    help="the server's git store (bare repo; created if missing; ORCA_CLOUD_STORE). Required.")
    sv.add_argument("--users", type=Path, default=env("USERS", cast=Path),
                    help='JSON file: {"users": [{"username", "password_hash", "display_name"}]} '
                         "(ORCA_CLOUD_USERS). Required.")
    sv.add_argument("--state-dir", type=Path, default=env("STATE_DIR", DEFAULT_STATE_DIR / "server", Path),
                    help="refresh tokens, and the token secret unless --jwt-secret-file (not in git; "
                         "ORCA_CLOUD_STATE_DIR)")
    sv.add_argument("--jwt-secret-file", type=Path, default=env("JWT_SECRET_FILE", cast=Path),
                    help="read the access-token signing key (hex, at least 32 bytes) from this file instead of "
                         "making one in --state-dir; it is never written (ORCA_CLOUD_JWT_SECRET_FILE)")
    sv.add_argument("--profiles-dir", type=Path, default=env("PROFILES_DIR", cast=Path),
                    help="OrcaSlicer's system profiles dir, for the overrides view and the presets/ files "
                         "(ORCA_CLOUD_PROFILES_DIR; flatpak: /var/lib/flatpak/app/com.orcaslicer.OrcaSlicer/current/"
                         "active/files/share/OrcaSlicer/profiles holds .opc caches, not JSON: use resources/profiles "
                         "from the source tag)")
    sv.add_argument("--mirror", metavar="URL", default=env("MIRROR"),
                    help="git remote to push the store's main to after each change (e.g. the NAS bare repo). "
                         "An empty --store is seeded from it once at startup. Never force-pushed. (ORCA_CLOUD_MIRROR)")
    sv.add_argument("--mirror-ssh-key", type=Path, metavar="FILE", default=env("MIRROR_SSH_KEY", cast=Path),
                    help="SSH private key for an ssh:// --mirror (ORCA_CLOUD_MIRROR_SSH_KEY)")
    sv.add_argument("--mirror-known-hosts", type=Path, metavar="FILE", default=env("MIRROR_KNOWN_HOSTS", cast=Path),
                    help="known_hosts for an ssh:// --mirror; host keys are checked strictly "
                         "(ORCA_CLOUD_MIRROR_KNOWN_HOSTS)")
    sv.add_argument("--trusted-proxies", type=int, metavar="N", default=env("TRUSTED_PROXIES", 0, int),
                    help="proxy hops in front of the server (a gateway, Caddy); with N > 0 the client address for "
                         "rate limits is the Nth X-Forwarded-For entry from the right, else the socket address "
                         "(default 0; ORCA_CLOUD_TRUSTED_PROXIES)")
    # Password reset by email (#24): off unless --smtp-host is set.
    sv.add_argument("--smtp-host", default=env("SMTP_HOST"),
                    help="SMTP relay for password-reset mail; unset = reset by email is off and only the admin "
                         "can reset (set-password) (ORCA_CLOUD_SMTP_HOST)")
    sv.add_argument("--smtp-port", type=int, default=env("SMTP_PORT", 587, int),
                    help="587 = STARTTLS (default), 465 = implicit TLS (ORCA_CLOUD_SMTP_PORT)")
    sv.add_argument("--smtp-user", default=env("SMTP_USER"), help="SMTP login, if the relay needs one "
                    "(ORCA_CLOUD_SMTP_USER)")
    sv.add_argument("--smtp-password-file", type=Path, metavar="FILE", default=env("SMTP_PASSWORD_FILE", cast=Path),
                    help="file holding the SMTP password (a mounted secret; never the value itself; "
                         "ORCA_CLOUD_SMTP_PASSWORD_FILE)")
    sv.add_argument("--mail-from", default=env("MAIL_FROM"),
                    help="From: address of reset mail; required with --smtp-host (ORCA_CLOUD_MAIL_FROM)")
    sv.add_argument("--public-url", default=env("PUBLIC_URL"),
                    help="the server's address as users reach it, e.g. https://orca.example.com; the reset link "
                         "is built from it, never from the request; required with --smtp-host "
                         "(ORCA_CLOUD_PUBLIC_URL)")
    hp = sub.add_parser("hash-password", help="print a password hash for the users file")
    hp.add_argument("--stdin", action="store_true", help="read the password from stdin instead of a prompt")
    sp = sub.add_parser("set-password", help="give a users-file user a new password (in --state-dir/passwords.json)",
                        description="Writes the new hash to passwords.json in the server's state dir. The running "
                                    "server picks it up without a restart and signs the user out everywhere. "
                                    "Putting a new hash in the users file later wins over this one.")
    sp.add_argument("username")
    sp.add_argument("--users", type=Path, default=env("USERS", cast=Path),
                    help="the server's users file (ORCA_CLOUD_USERS). Required.")
    sp.add_argument("--state-dir", type=Path, default=env("STATE_DIR", DEFAULT_STATE_DIR / "server", Path),
                    help="the server's state dir (ORCA_CLOUD_STATE_DIR)")
    sp.add_argument("--stdin", action="store_true", help="read the password from stdin instead of a prompt")
    return ap


def load_users(path):
    from .auth import User

    data = json.loads(Path(path).read_text())
    users = [User(u["username"], u["password_hash"], u.get("display_name", ""), u.get("email", ""))
             for u in data.get("users", [])]
    if not users:
        raise SystemExit(f"{path}: no users")
    return users


def load_or_create_secret(path) -> bytes:
    """The key that signs access tokens. Made once, kept private, reused after restarts."""
    path = Path(path)
    try:
        return bytes.fromhex(path.read_text().strip())
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex() + "\n")
    return key


def open_store(args):
    """The server's store, seeded from --mirror if it is empty, and its mirror pusher
    (started; None without --mirror)."""
    from .cloudstore import ProfileStore
    from .mirror import Mirror
    from .overrides import SystemProfiles

    system = SystemProfiles(args.profiles_dir, require=True) if args.profiles_dir else None
    if not args.mirror:
        return ProfileStore(args.store, system=system), None
    mirror = Mirror(args.store, args.mirror, ssh_key=args.mirror_ssh_key, known_hosts=args.mirror_known_hosts)
    mirror.seed()
    store = ProfileStore(args.store, on_commit=mirror.notify, system=system)
    mirror.start()
    return store, mirror


def jwt_secret(args) -> bytes:
    """The access-token signing key: from --jwt-secret-file (a mounted secret) if given, else
    made once in --state-dir and reused."""
    if args.jwt_secret_file is None:
        return load_or_create_secret(args.state_dir / "jwt-secret")
    try:
        key = bytes.fromhex(Path(args.jwt_secret_file).read_text().strip())
    except (OSError, ValueError) as e:
        raise SystemExit(f"--jwt-secret-file {args.jwt_secret_file}: {e}")
    if len(key) < 32:
        raise SystemExit(f"--jwt-secret-file {args.jwt_secret_file}: need at least 32 bytes (64 hex digits)")
    return key


def mail_settings(args):
    """(sender or None, public_url or None) for password reset by email; SystemExit(2) with the
    reason when --smtp-host is set but the rest is not usable."""
    from urllib.parse import urlsplit

    from .mailer import SmtpSender

    if not args.smtp_host:
        return None, None

    def fail(msg):
        print(f"error: {msg}", file=sys.stderr)
        raise SystemExit(2)

    if not args.public_url:
        fail("--smtp-host needs --public-url (ORCA_CLOUD_PUBLIC_URL) to build the reset link")
    if urlsplit(args.public_url).scheme not in ("http", "https") or not urlsplit(args.public_url).netloc:
        fail(f"--public-url must be http(s)://host[:port], not {args.public_url!r}")
    if not args.mail_from:
        fail("--smtp-host needs --mail-from (ORCA_CLOUD_MAIL_FROM)")
    password = None
    if args.smtp_password_file is not None:
        try:
            password = Path(args.smtp_password_file).read_text().strip()
        except OSError as e:
            fail(f"--smtp-password-file: {e.strerror}")
    return SmtpSender(args.smtp_host, args.smtp_port, args.smtp_user, password, args.mail_from), args.public_url


def _serve(args) -> int:
    import logging

    from .auth import Auth
    from .mirror import MirrorError
    from .server import serve

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(name)s %(message)s")
    host, _, port = args.listen.rpartition(":")
    try:
        sender, public_url = mail_settings(args)
    except SystemExit as e:
        return int(e.code)
    log = logging.getLogger("orca_config_cloud.server")
    log.info("password reset by email: %s", "on" if sender else "off")
    auth = Auth(load_users(args.users), jwt_secret(args), args.state_dir / "auth-state.json")
    try:
        store, mirror = open_store(args)
    except MirrorError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    def _stop(signum, frame):  # SIGTERM (a pod stopping): leave serve_forever the way ^C does
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    try:
        serve(host or "127.0.0.1", int(port), store, auth, system=store.system,
              themes_dir=args.state_dir / "themes", trusted_proxies=args.trusted_proxies,
              mail_sender=sender, public_url=public_url)
    except KeyboardInterrupt:
        log.info("stopping")
    finally:
        if mirror is not None:
            mirror.flush(30)
            mirror.stop()
    return 0


def _read_new_password(args, nothing_done: str):
    """A new password from stdin (--stdin) or typed twice at a prompt; None after printing why not."""
    if args.stdin:
        pw = sys.stdin.readline().rstrip("\n")
    else:
        # Ask twice: a typo here gives a hash for a password nobody knows (#25).
        pw = getpass.getpass("Password: ")
        if getpass.getpass("Password again: ") != pw:
            print(f"the passwords do not match; {nothing_done}", file=sys.stderr)
            return None
    if not pw:
        print("empty password", file=sys.stderr)
        return None
    return pw


def _hash_password(args) -> int:
    from .auth import hash_password

    pw = _read_new_password(args, "no hash was printed")
    if pw is None:
        return 2
    print(hash_password(pw))
    return 0


def _set_password(args) -> int:
    from .auth import hash_password
    from .passwords import PasswordStore

    users = load_users(args.users)
    user = next((u for u in users if u.username == args.username), None)
    if user is None:
        print(f"{args.username}: not in {args.users}; set-password never adds a user", file=sys.stderr)
        return 2
    pw = _read_new_password(args, "nothing was changed")
    if pw is None:
        return 2
    PasswordStore(args.state_dir / "passwords.json").set(user, hash_password(pw), users)
    print(f"password set for {user.username}; their OrcaSlicer sessions are signed out")
    return 0


def _print_report(r, user_dir):
    for k in r.pushed:
        print(f"push  {k}")
    for k in r.deleted_in_store:
        print(f"delete-in-store  {k}")
    for k in r.pulled:
        print(f"pull  {k}")
    for k in r.deleted_locally:
        print(f"delete-locally  {k}  (backup kept)")
    for k in r.deferred:
        print(f"waiting  {k}  (OrcaSlicer is open; applied on a sync after it closes)")
    for k in r.skipped:
        print(f"skipped  {k}  (changed during the sync; next run)")
    for c in r.conflicts:
        print(f"CONFLICT  {c}")
    for n in r.notes:
        print(f"note  {n}")
    for s in find_sync_conflicts(user_dir):
        print(f"Syncthing conflict leftover (not synced): {s}")
    if r.nothing_done():
        print("in sync")
    elif r.commit:
        print(f"store commit {r.commit[:12]}")
    if r.dry_run:
        print("(status only: nothing was changed)")


def main(argv=None) -> int:
    ap = _parser()
    args = ap.parse_args(argv)
    if args.cmd == "serve":
        missing = [f for f in ("store", "users") if getattr(args, f) is None]
        if missing:
            ap.error("serve needs " + " and ".join(f"--{f} (or ORCA_CLOUD_{f.upper()})" for f in missing))
        return _serve(args)
    if args.cmd == "hash-password":
        return _hash_password(args)
    if args.cmd == "set-password":
        if args.users is None:
            ap.error("set-password needs --users (or ORCA_CLOUD_USERS)")
        return _set_password(args)
    if args.target_is_copy and is_live_orca_dir(args.orca_dir):
        print(f"refusing: {args.orca_dir} is a live OrcaSlicer dir, not a copy", file=sys.stderr)
        return 2
    folder = args.user_folder or user_folder_from_conf(args.orca_dir)
    m = Machine(
        data_dir=args.orca_dir,
        user_folder=folder,
        state_dir=args.state_dir,
        remote_url=args.remote,
        device=args.device,
        orca_running=(lambda: False) if args.target_is_copy else (lambda: bool(orca_pids_using(args.orca_dir))),
    )
    try:
        return _run(args, m, folder)
    except StoreRemoteMismatch as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _run(args, m, folder) -> int:
    if getattr(args, "switch_remote", False):
        old = switch_remote(m)
        if old != args.remote:
            print(f"switched store: {old} -> {args.remote}")
    if args.cmd == "log":
        store = m.store()
        store.fetch()
        for h in store.history(args.key):
            print(f"{h['commit'][:12]}  {h['date']}  {h['author']}  {h['subject']}")
        return 0
    r = sync(m, dry_run=(args.cmd == "status"))
    _print_report(r, Path(args.orca_dir) / "user" / folder)
    return 0
