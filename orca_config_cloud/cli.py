"""Command line: python3 -m orca_config_cloud {status,sync,log} ..."""

from __future__ import annotations

import argparse
import json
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
    return ap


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
    args = _parser().parse_args(argv)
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
