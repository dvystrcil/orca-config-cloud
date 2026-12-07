"""The server-side profile store: OrcaCloud's sync model kept in a git repository.

OrcaSlicer (v2.5.3, src/slic3r/Utils/OrcaCloudServiceAgent.cpp) syncs each user preset as a
"profile": a UUID `id`, a `name`, and `content`, a flat map of the values that differ from
the preset's system parent, each serialized as a string (`get_differed_values_to_update`).
The server stamps every write with `updated_time`, which the client sends back as
`original_updated_time` for optimistic concurrency, and hands out a pull cursor.

Layout of the repository (bare, branch "main"), one commit per write:
    profiles/<filament|process|machine>/<name>.json   {id, name, type, created_time,
                                                     updated_time, content}
    deleted/<id>.json                                 {id, name, type, deleted_time}
    presets/<filament|process|machine>/<name>.json    the same preset as the file Orca writes
    presets/<filament|process|machine>/<name>.info    "base_id = <id>" (ondisk.py)

presets/ is the old sync tool's layout, which vt350's import_presets.py reads. Each write,
rename or delete of a profile updates its presets/ file in the same commit. Files there that
no profile has written yet (seeded from the sync tool's history) are left alone until one does.

Times come from one store-wide clock that never repeats or goes back: each write gets
max(now, last + 1). So "everything with a time after the cursor" never misses a write that
landed in the same second as the previous pull.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

# Orca's IoT type strings (src/libslic3r/Preset.hpp PRESET_IOT_*_TYPE) -> the folder names
# this project already uses for presets (presets.PRESET_TYPES).
TYPE_FOLDERS = {"filament": "filament", "print": "process", "printer": "machine"}
FOLDER_TYPES = {v: k for k, v in TYPE_FOLDERS.items()}
PROFILES, DELETED, PRESETS = "profiles", "deleted", "presets"
log = logging.getLogger("orca_config_cloud.cloudstore")

_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class StoreError(RuntimeError):
    pass


class BadRequest(ValueError):
    pass


def is_uuid(value) -> bool:
    return isinstance(value, str) and bool(_UUID.match(value))


def safe_filename(name: str) -> str:
    """A preset name as one path component. Orca names can hold almost anything; only the
    separator and a leading dot are a problem in a git path."""
    out = name.replace("%", "%25").replace("/", "%2F").replace("\0", "")
    return "%2E" + out[1:] if out.startswith(".") else out


def profile_path(rec: dict) -> str:
    return f"{PROFILES}/{TYPE_FOLDERS[rec['type']]}/{safe_filename(rec['name'])}.json"


def preset_paths(ptype: str, name: str):
    """(json path, info path) in presets/, named as Orca names the file (the preset name), or
    None if the name can't be one file name."""
    if not name or "/" in name or "\0" in name or name in (".", "..") or name.startswith("."):
        return None
    base = f"{PRESETS}/{TYPE_FOLDERS[ptype]}/{name}"
    return f"{base}.json", f"{base}.info"


def _dump(obj) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


class ProfileStore:
    def __init__(self, repo_dir, clock=time.time, author="orca-config-cloud server", on_commit=None, system=None):
        self.repo_dir = Path(repo_dir)
        # System profiles (overrides.SystemProfiles) for the presets/ files: the parent to diff
        # against, its current name and base_id. None writes them from the content alone.
        self.system = system
        self.clock = clock
        self.author = author
        # Called after each commit lands on main (the mirror push hook). It must not block.
        self.on_commit = on_commit
        self._lock = threading.RLock()
        self._ensure_repo()
        self._load()

    # -- git plumbing -----------------------------------------------------------------------
    def _git(self, *args, input=None, env=None, check=True) -> subprocess.CompletedProcess:
        full_env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        full_env.update(env or {})
        r = subprocess.run(["git", "--git-dir", str(self.repo_dir), *args], input=input,
                           capture_output=True, env=full_env)
        if check and r.returncode != 0:
            raise StoreError(f"git {' '.join(args)} failed: {r.stderr.decode(errors='replace').strip()}")
        return r

    def _ensure_repo(self):
        if not (self.repo_dir / "HEAD").exists():
            self.repo_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.repo_dir)], check=True,
                           capture_output=True)

    def head(self):
        r = self._git("rev-parse", "--verify", "-q", "refs/heads/main^{commit}", check=False)
        return r.stdout.decode().strip() or None

    def resolve(self, rev: str):
        """A commit sha for rev (HEAD, a sha, a short sha), or None."""
        if not re.fullmatch(r"[0-9A-Za-z^~/._-]{1,80}", rev or ""):
            return None
        if rev == "HEAD":
            rev = "refs/heads/main"
        r = self._git("rev-parse", "--verify", "-q", rev + "^{commit}", check=False)
        return r.stdout.decode().strip() or None

    def _tree_files(self, commit, prefix) -> dict:
        """{path: blob sha} under prefix at commit."""
        if not commit:
            return {}
        out = self._git("ls-tree", "-r", "-z", "--full-tree", commit, "--", prefix).stdout
        files = {}
        for entry in filter(None, out.split(b"\0")):
            meta, _, path = entry.partition(b"\t")
            files[path.decode("utf-8")] = meta.split()[2].decode()
        return files

    def _cat(self, shas: list) -> dict:
        if not shas:
            return {}
        out = self._git("cat-file", "--batch", input=("\n".join(shas) + "\n").encode()).stdout
        result, pos = {}, 0
        for sha in shas:
            nl = out.index(b"\n", pos)
            size = int(out[pos:nl].split()[2])
            result[sha] = out[nl + 1:nl + 1 + size]
            pos = nl + 1 + size + 1
        return result

    def _read_json_tree(self, commit, prefix) -> dict:
        files = self._tree_files(commit, prefix)
        blobs = self._cat(list(files.values()))
        return {path: json.loads(blobs[sha]) for path, sha in files.items() if path.endswith(".json")}

    def _commit(self, writes: dict, deletes: list, message: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
            parent = self.head()
            if parent:
                self._git("read-tree", parent, env=env)
            lines = [f"0 {'0' * 40}\t{p}" for p in deletes]
            for path, data in writes.items():
                sha = self._git("hash-object", "-w", "--stdin", input=data).stdout.decode().strip()
                lines.append(f"100644 {sha}\t{path}")
            self._git("update-index", "--index-info", input=("\n".join(lines) + "\n").encode(), env=env)
            tree = self._git("write-tree", env=env).stdout.decode().strip()
        who = {"GIT_AUTHOR_NAME": self.author, "GIT_AUTHOR_EMAIL": "orca-config-cloud@localhost"}
        who |= {"GIT_COMMITTER_NAME": who["GIT_AUTHOR_NAME"], "GIT_COMMITTER_EMAIL": who["GIT_AUTHOR_EMAIL"]}
        args = ["commit-tree", tree] + (["-p", parent] if parent else [])
        commit = self._git(*args, input=message.encode(), env=who).stdout.decode().strip()
        # Compare-and-swap on the branch: a concurrent writer outside this process fails loudly.
        self._git("update-ref", "refs/heads/main", commit, parent or "0" * 40)
        if self.on_commit is not None:
            self.on_commit()
        return commit

    def _preset_writes(self, rec) -> dict:
        """The presets/ files for a profile record. A failure is logged, never raised: the
        sync itself must still succeed."""
        paths = preset_paths(rec["type"], rec["name"])
        if paths is None:
            log.warning("presets/: %r can't be a file name; not written", rec["name"])
            return {}
        try:
            from .ondisk import render

            data, info = render(rec["content"], TYPE_FOLDERS[rec["type"]], rec["name"], self.system)
        except Exception:  # noqa: BLE001
            log.exception("presets/: rendering %s/%s failed; not written", TYPE_FOLDERS[rec["type"]], rec["name"])
            return {}
        return dict(zip(paths, (data, info)))

    @staticmethod
    def _preset_deletes(rec, keep=None) -> list:
        paths = preset_paths(rec["type"], rec["name"])
        return [] if paths is None or paths == keep else list(paths)

    # -- state ------------------------------------------------------------------------------
    def _load(self):
        head = self.head()
        self._profiles = {}  # id -> record
        for rec in self._read_json_tree(head, PROFILES).values():
            self._profiles[rec["id"]] = rec
        self._deleted = {rec["id"]: rec for rec in self._read_json_tree(head, DELETED).values()}
        times = [r["updated_time"] for r in self._profiles.values()] + \
                [r["deleted_time"] for r in self._deleted.values()]
        self._clock = max(times, default=0)

    def _tick(self) -> int:
        self._clock = max(int(self.clock()), self._clock + 1)
        return self._clock

    def cursor(self) -> int:
        return self._clock

    def get(self, pid):
        rec = self._profiles.get(pid)
        return json.loads(json.dumps(rec)) if rec else None

    def profiles(self) -> list:
        with self._lock:
            return sorted((json.loads(json.dumps(r)) for r in self._profiles.values()),
                          key=lambda r: (TYPE_FOLDERS[r["type"]], r["name"].lower()))

    @staticmethod
    def server_profile(rec):
        return {"id": rec["id"], "name": rec["name"], "updated_time": rec["updated_time"],
                "created_time": rec["created_time"]}

    # -- protocol ---------------------------------------------------------------------------
    def pull(self, cursor=None) -> dict:
        with self._lock:
            since = int(cursor) if cursor else 0
            upserts = [{"id": r["id"], "name": r["name"], "content": r["content"],
                        "updated_time": r["updated_time"], "created_time": r["created_time"]}
                       for r in self._profiles.values() if r["updated_time"] > since]
            upserts.sort(key=lambda u: u["updated_time"])
            deletes = [r["id"] for r in sorted(self._deleted.values(), key=lambda d: d["deleted_time"])
                       if r["deleted_time"] > since]
            return {"next_cursor": max(self._clock, since), "upserts": upserts, "deletes": deletes}

    def push(self, pid, name, content, original_updated_time=None, force=False, message=None):
        """Returns (http_status, body) exactly as sync_push in the client expects them."""
        if not is_uuid(pid):
            raise BadRequest("id must be a UUID")
        if not isinstance(name, str) or not name.strip():
            raise BadRequest("name is required")
        if not isinstance(content, dict):
            raise BadRequest("content must be an object")
        ptype = content.get("type")
        if ptype not in TYPE_FOLDERS:
            raise BadRequest(f"content.type must be one of {sorted(TYPE_FOLDERS)}")
        content = {k: v for k, v in content.items() if k != "updated_time"}

        with self._lock:
            current = self._profiles.get(pid)
            original = str(original_updated_time) if original_updated_time not in (None, "") else None
            if not force:
                if current is not None and original is None:
                    return 409, {"code": -2, "message": "duplicate_profile_uuid",
                                 "server_profile": self.server_profile(current)}
                if current is not None and original != str(current["updated_time"]):
                    return 409, {"code": -1, "message": "version_conflict",
                                 "server_profile": self.server_profile(current)}
                if current is None and pid in self._deleted and original is not None:
                    return 409, {"code": -3, "message": "profile_deleted", "server_profile": None}

            rec = {"id": pid, "name": name, "type": ptype, "content": content}
            path = profile_path(rec)
            clash = next((r for r in self._profiles.values()
                          if r["id"] != pid and profile_path(r) == path), None)
            if clash is not None:
                return 409, {"code": -2, "message": "duplicate_profile_name",
                             "server_profile": self.server_profile(clash)}

            now = self._tick()
            rec["created_time"] = current["created_time"] if current else now
            rec["updated_time"] = now
            deletes = []
            if current is not None and profile_path(current) != path:
                deletes.append(profile_path(current))
            if pid in self._deleted:
                deletes.append(f"{DELETED}/{pid}.json")
            writes = {path: _dump(rec)}
            if current is not None:
                deletes += self._preset_deletes(current, keep=preset_paths(ptype, name))
            writes.update(self._preset_writes(rec))
            verb = "update" if current else "create"
            self._commit(writes, deletes,
                         message or f"{verb} {TYPE_FOLDERS[ptype]}/{name}" + (" (force)" if force else ""))
            self._profiles[pid] = rec
            self._deleted.pop(pid, None)
            return 200, self.server_profile(rec)

    def delete(self, pid) -> int:
        with self._lock:
            current = self._profiles.get(pid)
            if current is None:
                return 204
            tomb = {"id": pid, "name": current["name"], "type": current["type"], "deleted_time": self._tick()}
            self._commit({f"{DELETED}/{pid}.json": _dump(tomb)},
                         [profile_path(current)] + self._preset_deletes(current),
                         f"delete {TYPE_FOLDERS[current['type']]}/{current['name']}")
            del self._profiles[pid]
            self._deleted[pid] = tomb
            return 200

    # -- history (web UI) -------------------------------------------------------------------
    def _paths_of(self, pid) -> list:
        """Every path this profile has had: renames change the file name, not the id."""
        names = set()
        out = self._git("log", "--format=%H", "refs/heads/main", "--", PROFILES, check=False).stdout.decode()
        for commit in out.split():
            for path, rec in self._changed_records(commit).items():
                if rec.get("id") == pid:
                    names.add(path)
        return sorted(names)

    def _changed_records(self, commit) -> dict:
        out = self._git("diff-tree", "--no-commit-id", "-r", "--root", "-z", commit, "--", PROFILES).stdout
        parts = [p for p in out.split(b"\0") if p]
        recs = {}
        for meta, path in zip(parts[::2], parts[1::2]):
            new_sha = meta.split()[3].decode()
            if set(new_sha) != {"0"}:
                recs[path.decode()] = json.loads(self._cat([new_sha])[new_sha])
        return recs

    def history(self, pid) -> list:
        """Commits in which this profile changed, newest first."""
        with self._lock:
            if not self.head():
                return []
            paths = self._paths_of(pid)
            if not paths:
                return []
            out = self._git("log", "--format=%H%x1f%ct%x1f%s", "refs/heads/main", "--", *paths).stdout.decode()
            rows = []
            for line in out.splitlines():
                commit, ts, subject = line.split("\x1f")
                rec = self.read_version(commit, pid)
                if rec is None:
                    continue
                rows.append({"commit": commit, "time": int(ts), "subject": subject,
                             "updated_time": rec["updated_time"], "name": rec["name"]})
            return rows

    def read_version(self, commit, pid):
        """The profile as it was at commit, or None."""
        sha = self.resolve(commit)
        if not sha:
            return None
        for rec in self._read_json_tree(sha, PROFILES).values():
            if rec.get("id") == pid:
                return rec
        return None

    def revert(self, pid, commit):
        """Write an old version of a profile as its newest version. Orca pulls it like any
        other change, because it gets a new updated_time."""
        with self._lock:
            old = self.read_version(commit, pid)
            if old is None:
                raise BadRequest("that version does not exist")
            current = self._profiles.get(pid)
            original = current["updated_time"] if current else None
            short = self.resolve(commit)[:10]
            st, body = self.push(pid, old["name"], old["content"], original, force=current is None,
                                 message=f"revert {TYPE_FOLDERS[old['type']]}/{old['name']} to {short}")
            if st != 200:
                raise StoreError(f"revert failed: {body}")
            return body


def new_user_id(username: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"orca-config-cloud:user:{username}"))
