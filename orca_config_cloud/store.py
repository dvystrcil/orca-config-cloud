"""The self-hosted store: a git repository on the owner's own server.

Layout of the store repo (branch "main"):
    presets/<type>/<name>.json   the preset, byte-for-byte as Orca wrote it
    presets/<type>/<name>.info   portable .info fields only ("base_id = ...")

Every sync is one commit, so the full history of every preset is kept and any old version
can be read back. The local side is a bare clone (no work tree to get out of step); commits
are built with plumbing commands on a temporary index. A push that is not a fast-forward
(another machine synced in between) raises StoreRaceError and the caller plans again: the
store is never force-pushed.

The store's URL is recorded in the bare clone on first use. A later run with a different URL
raises StoreRemoteMismatch rather than following it, so a mistyped or stale --remote can't
send presets to the wrong place; switch_remote() checks the new store and records it.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from .presets import PRESET_TYPES, Preset, parse_info, portable_info

PREFIX = "presets"


class StoreError(RuntimeError):
    pass


class StoreRaceError(StoreError):
    """The store moved since fetch(): fetch and plan again."""


class StoreRemoteMismatch(StoreError):
    """The URL given is not the one this clone was made from."""

    def __init__(self, stored: str, given: str, workdir):
        self.stored, self.given = stored, given
        super().__init__(
            f"--remote does not match the store this machine syncs with.\n"
            f"  stored: {stored}  (recorded in {workdir})\n"
            f"  given:  {given}\n"
            f"To keep using the stored one, pass --remote {stored}\n"
            f"To move this machine to the new one, run once: sync --switch-remote --remote {given}\n"
            f"  (it checks the new store can be fetched and is empty or shares history with the old one)"
        )


class GitStore:
    def __init__(self, workdir, remote_url: str, device: str, branch: str = "main"):
        self.workdir = Path(workdir)
        self.remote_url = remote_url
        self.device = device
        self.branch = branch
        self._fetched = None  # commit sha of the store at the last fetch(), None if empty

    # -- plumbing ---------------------------------------------------------------------------
    def _git(self, *args, input=None, env=None, check=True) -> subprocess.CompletedProcess:
        full_env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        full_env.update(env or {})
        r = subprocess.run(
            ["git", "--git-dir", str(self.workdir), *args],
            input=input, capture_output=True, env=full_env,
        )
        if check and r.returncode != 0:
            raise StoreError(f"git {' '.join(args)} failed: {r.stderr.decode(errors='replace').strip()}")
        return r

    def _ensure_repo(self, check_url: bool = True):
        if not (self.workdir / "HEAD").exists():
            self.workdir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", "-b", self.branch, str(self.workdir)], check=True,
                           capture_output=True)
            self._git("remote", "add", "origin", self.remote_url)
        stored = self.stored_url()
        if check_url and stored != self.remote_url:
            raise StoreRemoteMismatch(stored, self.remote_url, self.workdir)

    @property
    def _tracking_ref(self) -> str:
        return f"refs/remotes/origin/{self.branch}"

    def _rev(self, ref: str):
        r = self._git("rev-parse", "--verify", "-q", ref + "^{commit}", check=False)
        return r.stdout.decode().strip() or None

    def _read_tree(self, commit) -> dict:
        if commit is None:
            return {}
        out = self._git("ls-tree", "-r", "-z", "--full-tree", commit, "--", PREFIX).stdout
        blobs = {}
        for entry in filter(None, out.split(b"\0")):
            meta, _, path = entry.partition(b"\t")
            blobs[path.decode("utf-8")] = meta.split()[2].decode()
        contents = self._cat_blobs(list(blobs.values()))
        presets = {}
        for path, sha in blobs.items():
            parts = path.split("/")
            if len(parts) != 3 or parts[1] not in PRESET_TYPES or not parts[2].endswith(".json"):
                continue
            ptype, name = parts[1], parts[2][: -len(".json")]
            info_sha = blobs.get(f"{PREFIX}/{ptype}/{name}.info")
            info = parse_info(contents[info_sha].decode("utf-8")) if info_sha else {}
            p = Preset(ptype, name, contents[sha], portable_info(info))
            presets[p.key] = p
        return presets

    def _cat_blobs(self, shas: list) -> dict:
        if not shas:
            return {}
        out = self._git("cat-file", "--batch", input=("\n".join(shas) + "\n").encode()).stdout
        result, pos = {}, 0
        for sha in shas:
            nl = out.index(b"\n", pos)
            _, _, size = out[pos:nl].split()
            start = nl + 1
            result[sha] = out[start:start + int(size)]
            pos = start + int(size) + 1
        return result

    # -- public API -------------------------------------------------------------------------
    def stored_url(self):
        """The store URL recorded in the local clone (None before the first use)."""
        if not (self.workdir / "HEAD").exists():
            return None
        r = self._git("config", "--get", "remote.origin.url", check=False)
        return r.stdout.decode().strip() or None

    def switch_remote(self) -> bool:
        """Record self.remote_url as the store, after checking it: it must fetch, and be
        either empty or share history with what was fetched from the old store. Raises
        StoreError (and records nothing) otherwise.

        Returns True when the new store contains everything last fetched from the old one
        (the same store, moved), so the caller's sync base still holds; False when it does
        not (empty, or an older or diverged copy) and the base must be dropped."""
        self._ensure_repo(check_url=False)
        candidate = "refs/orca-config-cloud/switch-candidate"
        r = self._git("fetch", "-q", "--no-tags", self.remote_url, f"+refs/heads/{self.branch}:{candidate}",
                      check=False)
        try:
            if r.returncode != 0 and b"couldn't find remote ref" not in r.stderr:
                raise StoreError(f"cannot fetch the new store {self.remote_url}: "
                                 f"{r.stderr.decode(errors='replace').strip()}")
            new, old = self._rev(candidate), self._rev(self._tracking_ref)
            if new and old and self._git("merge-base", old, new, check=False).returncode != 0:
                raise StoreError(f"the new store {self.remote_url} has no history in common with the old "
                                 f"store {self.stored_url()}: refusing to switch (is it the right store?)")
            self._git("remote", "set-url", "origin", self.remote_url)
            if new:
                self._git("update-ref", self._tracking_ref, new)
            elif old:
                self._git("update-ref", "-d", self._tracking_ref)
        finally:
            self._git("update-ref", "-d", candidate, check=False)
        if new is None:
            return False
        return old is None or self._git("merge-base", "--is-ancestor", old, new, check=False).returncode == 0

    def fetch(self) -> dict:
        """Fetch the store and return its presets {key: Preset}."""
        self._ensure_repo()
        r = self._git("fetch", "-q", "origin", f"+refs/heads/{self.branch}:{self._tracking_ref}", check=False)
        if r.returncode != 0 and b"couldn't find remote ref" not in r.stderr:
            raise StoreError(f"git fetch failed: {r.stderr.decode(errors='replace').strip()}")
        self._fetched = self._rev(self._tracking_ref)
        return self._read_tree(self._fetched)

    def commit_and_push(self, writes: dict, deletes: set, message: str):
        """Commit writes/deletes on top of the last fetch() and push. Returns the new commit
        sha, or None when the store already had exactly this content."""
        self._ensure_repo()
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
            if self._fetched:
                self._git("read-tree", self._fetched, env=env)
            # --index-info works without a work tree; mode 0 removes an entry.
            lines = []
            for key in sorted(deletes):
                for ext in (".json", ".info"):
                    lines.append(f"0 {'0' * 40}\t{PREFIX}/{key}{ext}")
            for key, p in sorted(writes.items()):
                info_text = "".join(f"{k} = {v}\n" for k, v in portable_info(p.info).items())
                for ext, data in ((".json", p.json_bytes), (".info", info_text.encode())):
                    sha = self._git("hash-object", "-w", "--stdin", input=data).stdout.decode().strip()
                    lines.append(f"100644 {sha}\t{PREFIX}/{key}{ext}")
            if lines:
                self._git("update-index", "--index-info", input=("\n".join(lines) + "\n").encode(), env=env)
            tree = self._git("write-tree", env=env).stdout.decode().strip()

        if self._fetched and tree == self._git("rev-parse", self._fetched + "^{tree}").stdout.decode().strip():
            return None
        who = {
            "GIT_AUTHOR_NAME": f"orca-config-cloud ({self.device})",
            "GIT_AUTHOR_EMAIL": f"orca-config-cloud@{self.device}",
        }
        who |= {"GIT_COMMITTER_NAME": who["GIT_AUTHOR_NAME"], "GIT_COMMITTER_EMAIL": who["GIT_AUTHOR_EMAIL"]}
        parents = ["-p", self._fetched] if self._fetched else []
        commit = self._git("commit-tree", tree, *parents, input=message.encode(), env=who).stdout.decode().strip()

        r = self._git("push", "-q", "origin", f"{commit}:refs/heads/{self.branch}", check=False)
        if r.returncode != 0:
            err = r.stderr.decode(errors="replace")
            if "non-fast-forward" in err or "fetch first" in err or "rejected" in err:
                raise StoreRaceError("the store changed during this sync")
            raise StoreError(f"git push failed: {err.strip()}")
        self._git("update-ref", self._tracking_ref, commit)
        self._git("update-ref", f"refs/heads/{self.branch}", commit)
        self._fetched = commit
        return commit

    def history(self, key: str) -> list:
        """Commits that touched a preset, newest first."""
        self._ensure_repo()
        ref = self._fetched or self._rev(self._tracking_ref)
        if not ref:
            return []
        out = self._git("log", "--format=%H%x1f%cI%x1f%an%x1f%s", ref, "--",
                        f"{PREFIX}/{key}.json", f"{PREFIX}/{key}.info").stdout.decode()
        rows = [line.split("\x1f") for line in out.splitlines() if line]
        return [dict(zip(("commit", "date", "author", "subject"), row)) for row in rows]

    def read_version(self, commit: str, key: str):
        """The preset as it was at `commit` (None if it did not exist then)."""
        return self._read_tree(commit).get(key)
