"""One sync run for one machine: fetch the store, scan Orca's user folder, plan, push to the
store, then write incoming presets locally (only while Orca is closed)."""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .local import LocalWriter, orca_pids_using
from .plan import plan
from .store import GitStore, StoreRaceError

MAX_ATTEMPTS = 3


@dataclass
class Machine:
    data_dir: Path  # Orca's data dir (the folder holding OrcaSlicer.conf and user/)
    user_folder: str  # "default" when not logged in to a cloud, else the user id
    state_dir: Path  # this tool's own per-machine state: base.json, store clone, backups
    remote_url: str  # the self-hosted git store
    device: str
    orca_running: Callable[[], bool] | None = None  # default: an Orca has data_dir in use
    lock_timeout: float = 10.0

    def __post_init__(self):
        self.data_dir, self.state_dir = Path(self.data_dir), Path(self.state_dir)
        if self.orca_running is None:
            self.orca_running = lambda: bool(orca_pids_using(self.data_dir))

    def store(self) -> GitStore:
        return GitStore(self.state_dir / "store.git", self.remote_url, self.device)


@dataclass
class Report:
    dry_run: bool = False
    pushed: list = field(default_factory=list)
    deleted_in_store: list = field(default_factory=list)
    pulled: list = field(default_factory=list)
    deleted_locally: list = field(default_factory=list)
    deferred: list = field(default_factory=list)  # incoming, waiting for Orca to close
    skipped: list = field(default_factory=list)  # changed locally during the sync; next run
    conflicts: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    commit: str | None = None

    def nothing_done(self) -> bool:
        return not (self.pushed or self.deleted_in_store or self.pulled or self.deleted_locally
                    or self.deferred or self.skipped or self.conflicts)


def _load_base(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def _save_base(path: Path, base: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(base, indent=1, sort_keys=True))
    os.replace(tmp, path)


def _update(base: dict, changes: dict, keys=None):
    for k, v in changes.items():
        if keys is not None and k not in keys:
            continue
        if v is None:
            base.pop(k, None)
        else:
            base[k] = v


@contextmanager
def _single_run(state_dir: Path):
    state_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(state_dir / "sync.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"another sync is already running ({state_dir})") from None
        yield
    finally:
        os.close(fd)


def _message(device, p) -> str:
    lines = [f"sync from {device}: {len(p.store_writes)} updated, {len(p.store_deletes)} deleted"
             + (f", {len(p.conflicts)} conflict(s)" if p.conflicts else ""), ""]
    lines += [f"update {k}" for k in sorted(p.store_writes)]
    lines += [f"delete {k}" for k in sorted(p.store_deletes)]
    lines += [f"conflict {c}" for c in p.conflicts]
    return "\n".join(lines) + "\n"


def switch_remote(m: Machine, now: datetime | None = None) -> str:
    """Point this machine at m.remote_url after GitStore.switch_remote() has checked it.
    Returns the old URL. Unless the new store contains everything this machine last synced
    (the same store, moved), base.json is set aside (kept as base.json.before-switch-<stamp>):
    otherwise a preset the new store lacks would read as "deleted in the store" and be
    deleted here. Without a base the next sync deletes nothing: presets only here are
    pushed, presets only in the store are pulled, and differing ones are kept as conflicts."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    store = m.store()
    with _single_run(m.state_dir):
        old = store.stored_url()
        if not store.switch_remote():
            base_path = m.state_dir / "base.json"
            if base_path.exists():
                os.replace(base_path, base_path.with_name(f"base.json.before-switch-{stamp}"))
    return old


def sync(m: Machine, dry_run: bool = False, now: datetime | None = None) -> Report:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    base_path = m.state_dir / "base.json"
    writer = LocalWriter(m.data_dir, m.user_folder, m.state_dir / "backups", m.lock_timeout)
    store = m.store()
    report = Report(dry_run=dry_run)

    with _single_run(m.state_dir):
        base = _load_base(base_path)
        for _attempt in range(MAX_ATTEMPTS):
            remote = store.fetch()
            local = writer.scan()
            p = plan(base, local, remote, m.device, stamp)
            if dry_run:
                break
            try:
                report.commit = store.commit_and_push(p.store_writes, p.store_deletes, _message(m.device, p))
                break
            except StoreRaceError:
                continue
        else:
            raise RuntimeError("the store kept changing during the sync; try again")

        report.pushed = sorted(p.store_writes)
        report.deleted_in_store = sorted(p.store_deletes)
        report.conflicts, report.notes = list(p.conflicts), list(p.notes)
        incoming = sorted(set(p.local_writes) | set(p.local_deletes))
        if dry_run:
            report.pulled = sorted(p.local_writes)
            report.deleted_locally = sorted(p.local_deletes)
            return report

        _update(base, p.base_after_store)
        _save_base(base_path, base)

        if incoming:
            if m.orca_running():
                report.deferred = incoming
            else:
                expected = {k: (local[k].digest() if k in local else None) for k in incoming}
                done = writer.apply(p.local_writes, p.local_deletes, expected)
                _update(base, p.base_after_local, keys=done)
                _save_base(base_path, base)
                report.pulled = sorted(k for k in done if k in p.local_writes)
                report.deleted_locally = sorted(k for k in done if k in p.local_deletes)
                report.skipped = sorted(set(incoming) - done)
    return report
