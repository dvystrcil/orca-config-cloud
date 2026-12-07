"""Push the server's store to a mirror remote (#9 AC1), such as the NAS bare repo.

After each store commit (push, delete, revert) the server pushes refs/heads/main to the
mirror's main in a background thread. The sync request never waits for it and never fails
because of it. A push that fails (mirror down, network) is logged and tried again on the
next write, and once at startup. The mirror is never force-pushed: if its main has commits
the store lacks, the push is rejected and logged as a diverged mirror at ERROR level, every
time it is tried, until someone sorts it out by hand.

Seeding: a store with no main yet is filled once from the mirror's main before the server
loads it (seed()). The server's commits then sit on top of the mirror's history, so every
push is a fast-forward. If the mirror can't be read while the store is empty, seed() raises
rather than start a fresh history that could never be pushed.

SSH: give `ssh_key` and `known_hosts` (files) and git runs
`ssh -i KEY -o IdentitiesOnly=yes -o UserKnownHostsFile=FILE -o StrictHostKeyChecking=yes`.
Without them git uses GIT_SSH_COMMAND or ssh's defaults from the environment.
"""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
import threading
from pathlib import Path

log = logging.getLogger("orca_config_cloud.mirror")

BRANCH = "refs/heads/main"


class MirrorError(RuntimeError):
    pass


class Mirror:
    def __init__(self, store_dir, url: str, ssh_key=None, known_hosts=None, timeout=120):
        self.store_dir = Path(store_dir)
        self.url = url
        self.timeout = timeout
        self._env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        if ssh_key or known_hosts:
            cmd = ["ssh", "-o", "BatchMode=yes"]
            if ssh_key:
                cmd += ["-i", str(ssh_key), "-o", "IdentitiesOnly=yes"]
            if known_hosts:
                cmd += ["-o", f"UserKnownHostsFile={known_hosts}", "-o", "StrictHostKeyChecking=yes"]
            self._env["GIT_SSH_COMMAND"] = shlex.join(cmd)
        self._cond = threading.Condition()
        self._pending = False  # a push was asked for and has not started yet
        self._busy = False
        self._stopping = False
        self._thread = None
        self.last_error = None  # str of the last failed push, None after a good one

    # -- git --------------------------------------------------------------------------------
    def _git(self, *args):
        try:
            return subprocess.run(["git", "--git-dir", str(self.store_dir), *args], capture_output=True,
                                  env=self._env, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(args, 124, b"", f"timed out after {self.timeout}s".encode())

    def _head(self):
        r = self._git("rev-parse", "--verify", "-q", BRANCH + "^{commit}")
        return r.stdout.decode().strip() or None

    # -- seeding ----------------------------------------------------------------------------
    def seed(self) -> bool:
        """Fill an empty store from the mirror's main. Returns True if it seeded. A store that
        already has a main is left alone. An empty or branchless mirror seeds nothing."""
        if not (self.store_dir / "HEAD").exists():
            self.store_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.store_dir)], check=True,
                           capture_output=True)
        if self._head():
            return False
        r = self._git("fetch", "-q", "--no-tags", self.url, f"{BRANCH}:{BRANCH}")
        err = r.stderr.decode(errors="replace").strip()
        if r.returncode != 0:
            if "couldn't find remote ref" in err:
                log.info("mirror %s has no main yet: starting an empty store", self.url)
                return False
            raise MirrorError(f"the store is empty and the mirror {self.url} can't be read, so it can't be "
                              f"seeded; refusing to start a new history that would diverge from it: {err}")
        log.info("seeded the store from mirror %s at %s", self.url, (self._head() or "")[:12])
        return True

    # -- pushing ----------------------------------------------------------------------------
    def start(self):
        """Start the background pusher, and push once now (a retry of anything that failed
        before a restart)."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="mirror-push", daemon=True)
            self._thread.start()
        self.notify()

    def notify(self):
        """Ask for a push. Returns at once."""
        with self._cond:
            self._pending = True
            self._cond.notify_all()

    def flush(self, timeout=None) -> bool:
        """Wait until no push is pending or running. True if it got there in time."""
        with self._cond:
            return self._cond.wait_for(lambda: not self._pending and not self._busy, timeout)

    def stop(self):
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=self.timeout + 5)

    def _run(self):
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._pending or self._stopping)
                if self._stopping:
                    return
                self._pending, self._busy = False, True
            try:
                self.push_now()
            except Exception:  # noqa: BLE001 - the pusher must outlive any one failure
                log.exception("mirror push to %s crashed; will retry on the next write", self.url)
            finally:
                with self._cond:
                    self._busy = False
                    self._cond.notify_all()

    def push_now(self) -> bool:
        """Push the store's main to the mirror's main, never forced. True on success."""
        head = self._head()
        if head is None:
            return True
        r = self._git("push", "--porcelain", self.url, f"{head}:{BRANCH}")
        out = (r.stdout + r.stderr).decode(errors="replace").strip()
        if r.returncode == 0:
            if self.last_error is not None:
                log.info("mirror push to %s works again", self.url)
            self.last_error = None
            log.info("mirror %s at %s", self.url, head[:12])
            return True
        self.last_error = out
        if "non-fast-forward" in out or "fetch first" in out or "[rejected]" in out:
            log.error("MIRROR DIVERGED: %s has commits that the store does not; the server will not "
                      "force-push. Its main must be reconciled by hand before mirroring resumes. git said: %s",
                      self.url, out)
        else:
            log.warning("mirror push to %s failed; retrying on the next write: %s", self.url, out)
        return False
