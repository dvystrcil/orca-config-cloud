"""Writing presets into Orca's user folder safely.

Orca v2.5.3 keeps user presets in memory and writes them back on save; it does not watch the
folder. So incoming changes are written only while no Orca has this data dir open (the caller
checks orca_pids_using()), and even then:
  * under flock(<data_dir>/user.lock), the same advisory lock Orca takes around every preset
    file read/write (src/libslic3r/InstanceLock.cpp, Preset.cpp:146-149);
  * compare-and-swap: a preset is only replaced if it still has the content the plan was
    made from, otherwise it is skipped and re-planned next sync;
  * atomically (temp file + rename in the same folder);
  * the previous version is copied to a backup folder first (outside Orca's data dir).
"""

from __future__ import annotations

import errno
import fcntl
import os
import shutil
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .presets import merge_info, parse_info, render_info, scan_user_dir

ORCA_BINARIES = ("orca-slicer", "orcaslicer")


class LockTimeout(RuntimeError):
    pass


def _is_orca(pid_dir: Path) -> bool:
    try:
        argv0 = (pid_dir / "cmdline").read_bytes().split(b"\0", 1)[0].decode(errors="replace")
    except OSError:  # exited meanwhile
        return False
    base = os.path.basename(argv0).lower()
    return base in ORCA_BINARIES or base.startswith("orcaslicer_") or base.startswith("orca-slicer_")


def orca_pids(proc_root="/proc") -> list:
    """PIDs of every running OrcaSlicer process, whichever data dir it uses (flatpak shows up
    as /app/bin/orca-slicer, a container's as e.g. /opt/orcaslicer/bin/orca-slicer)."""
    return sorted(int(e.name) for e in Path(proc_root).iterdir() if e.name.isdigit() and _is_orca(e))


def _identity(path):
    st = os.stat(path)
    return st.st_dev, st.st_ino


def _paths_in_use(pid_dir: Path) -> list:
    """cwd and open files of a process, as paths inside its own mount namespace (what the
    kernel shows for these links). Raises OSError when they cannot be read, e.g. another
    user's process."""
    paths = [os.readlink(pid_dir / "cwd")]
    for fd in os.listdir(pid_dir / "fd"):
        try:
            target = os.readlink(pid_dir / "fd" / fd)
        except FileNotFoundError:  # closed meanwhile
            continue
        # sockets, pipes etc. read as "socket:[123]"; deleted files carry " (deleted)"
        if target.startswith("/") and not target.endswith(" (deleted)"):
            paths.append(target)
    return paths


def _uses_dir(pid_dir: Path, target) -> bool:
    """Whether this OrcaSlicer process has the data dir with identity `target` in use.

    Orca keeps files under its data dir open while it runs (cwd is <data dir>/log, plus
    log/debug_*.log and cache/*.lock). Each path is resolved through /proc/<pid>/root, so a
    flatpak or container Orca in another mount namespace is mapped to the real directory,
    and compared by (st_dev, st_ino), which a bind mount keeps.

    Conservative: when the process cannot be inspected, or none of its files sit under any
    Orca data dir (a folder with OrcaSlicer.conf), it counts as using `target`."""
    try:
        paths = _paths_in_use(pid_dir)
    except OSError:
        return True
    root = pid_dir / "root"
    seen_other_data_dir = False
    for path in paths:
        parts = Path(path).parts[1:]
        for depth in range(len(parts), 0, -1):
            ancestor = root.joinpath(*parts[:depth])
            try:
                if _identity(ancestor) == target:
                    return True
            except OSError:
                continue
            if os.path.exists(ancestor / "OrcaSlicer.conf"):
                seen_other_data_dir = True
    return not seen_other_data_dir


def orca_pids_using(data_dir, proc_root="/proc") -> list:
    """PIDs of the OrcaSlicer processes that use `data_dir` (see _uses_dir). Another Orca on
    the same machine, e.g. in a container with its own data dir, does not count."""
    try:
        target = _identity(data_dir)
    except OSError:
        return orca_pids(proc_root)  # cannot tell: every Orca counts
    return [pid for pid in orca_pids(proc_root) if _uses_dir(Path(proc_root) / str(pid), target)]


def live_orca_dirs() -> list:
    home = Path.home()
    return [home / ".var/app/com.orcaslicer.OrcaSlicer", home / ".config/OrcaSlicer"]


def is_live_orca_dir(path) -> bool:
    p = Path(path).expanduser().resolve()
    for live in live_orca_dirs():
        live = live.resolve()
        if p == live or live in p.parents:
            return True
    return False


@contextmanager
def orca_user_lock(data_dir, timeout: float):
    path = Path(data_dir) / "user.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EWOULDBLOCK, errno.EINTR):
                    raise
                if time.monotonic() >= deadline:
                    raise LockTimeout(f"{path} is held by another process (OrcaSlicer?)")
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _atomic_write(path: Path, data: bytes):
    tmp = path.with_name(f".{path.name}.occ-tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class LocalWriter:
    def __init__(self, data_dir, user_folder: str, backup_root, lock_timeout: float = 10.0):
        self.data_dir = Path(data_dir)
        self.user_dir = self.data_dir / "user" / user_folder
        self.backup_dir = Path(backup_root) / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.lock_timeout = lock_timeout

    @contextmanager
    def locked(self):
        with orca_user_lock(self.data_dir, self.lock_timeout):
            yield

    def scan(self) -> dict:
        with self.locked():
            return scan_user_dir(self.user_dir)

    def _backup(self, key: str):
        for ext in (".json", ".info"):
            src = self.user_dir / f"{key}{ext}"
            if src.exists():
                dst = self.backup_dir / f"{key}{ext}"
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

    def apply(self, writes: dict, deletes: set, expected: dict) -> set:
        """Write/delete presets. `expected[key]` is the digest the plan saw locally (None =
        absent); a preset that no longer matches is skipped. Returns the keys done."""
        done = set()
        with self.locked():
            current = scan_user_dir(self.user_dir)
            for key in sorted(set(writes) | set(deletes)):
                now = current.get(key)
                if (now.digest() if now else None) != expected.get(key):
                    continue
                self._backup(key)
                json_path = self.user_dir / f"{key}.json"
                info_path = self.user_dir / f"{key}.info"
                if key in deletes:
                    for path in (json_path, info_path):
                        if path.exists():
                            path.unlink()
                else:
                    p = writes[key]
                    json_path.parent.mkdir(parents=True, exist_ok=True)
                    old_info = parse_info(info_path.read_text(encoding="utf-8")) if info_path.exists() else None
                    _atomic_write(json_path, p.json_bytes)
                    _atomic_write(info_path, render_info(merge_info(old_info, p.info)).encode())
                done.add(key)
        return done
