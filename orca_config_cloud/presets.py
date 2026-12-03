"""Orca user presets on disk: the .json preset files and their .info sidecars.

Layout (Orca v2.5.3): <data_dir>/user/<user_folder>/{filament,process,machine}/<name>.json
with <name>.info next to each one, written by Preset::save_info
(src/libslic3r/Preset.cpp:734-758). The folder is "default" when not logged in to a cloud.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

PRESET_TYPES = ("filament", "process", "machine")

# Order and keys exactly as Preset::save_info writes them.
INFO_KEYS = ("sync_info", "user_id", "setting_id", "base_id", "updated_time")
# The only .info field that means the same thing on every machine: the setting_id of the
# system preset this one inherits from. The rest is per-account cloud bookkeeping.
PORTABLE_INFO_KEYS = ("base_id",)

# The JSON key that repeats the preset's own name, per preset type.
SELF_NAME_KEYS = {
    "filament": "filament_settings_id",
    "process": "print_settings_id",
    "machine": "printer_settings_id",
}


def parse_info(text: str) -> dict:
    """Parse a .info file like Preset::load_info does (INI-ish "key = value" lines)."""
    info = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key in ("setting_id", "base_id") and value == "null":
            value = ""
        info[key] = value
    return info


def portable_info(info: dict | None) -> dict:
    info = info or {}
    return {k: info.get(k, "") for k in PORTABLE_INFO_KEYS}


def merge_info(local: dict | None, portable: dict) -> dict:
    """The .info to write locally for a preset pulled from the store: the portable fields
    from the store, this machine's cloud bookkeeping (if it had any) kept as it was."""
    merged = {k: "" for k in INFO_KEYS}
    merged["updated_time"] = "0"
    if local:
        merged.update({k: v for k, v in local.items() if k in INFO_KEYS})
    merged.update({k: portable.get(k, "") for k in PORTABLE_INFO_KEYS})
    return merged


def render_info(info: dict) -> str:
    full = merge_info(None, {}) | {k: v for k, v in info.items() if k in INFO_KEYS}
    if not full.get("updated_time"):
        full["updated_time"] = "0"
    return "".join(f"{k} = {full[k]}\n" for k in INFO_KEYS)


@dataclass(frozen=True)
class Preset:
    """One user preset: what gets synced. `key` is "<type>/<name>"."""

    type: str
    name: str
    json_bytes: bytes
    info: dict = field(default_factory=dict)  # portable .info fields only

    @property
    def key(self) -> str:
        return f"{self.type}/{self.name}"

    def digest(self) -> str:
        h = hashlib.sha256()
        h.update(self.json_bytes)
        h.update(b"\0")
        h.update(json.dumps(portable_info(self.info), sort_keys=True).encode())
        return h.hexdigest()


def _is_syncthing_conflict(filename: str) -> bool:
    return ".sync-conflict-" in filename


def scan_user_dir(user_dir) -> dict:
    """Read every user preset under user_dir -> {key: Preset}. Read-only.

    Only top-level <name>.json files of the three type folders count; .info sidecars ride
    along. Skipped: Syncthing conflict copies, hidden/temp files, orphan .info files and
    sub-folders such as _local/ (bundles, which Orca syncs by bundle_id instead).
    """

    user_dir = Path(user_dir)
    found = {}
    for ptype in PRESET_TYPES:
        tdir = user_dir / ptype
        if not tdir.is_dir():
            continue
        for path in sorted(tdir.iterdir()):
            fn = path.name
            if not path.is_file() or not fn.endswith(".json") or fn.startswith("."):
                continue
            if _is_syncthing_conflict(fn):
                continue
            name = fn[: -len(".json")]
            info_path = path.with_suffix(".info")
            info = parse_info(info_path.read_text(encoding="utf-8")) if info_path.is_file() else {}
            p = Preset(ptype, name, path.read_bytes(), portable_info(info))
            found[p.key] = p
    return found


def find_sync_conflicts(user_dir) -> list:
    """Syncthing conflict leftovers among the presets (reported, never synced)."""

    user_dir = Path(user_dir)
    out = []
    for ptype in PRESET_TYPES:
        tdir = user_dir / ptype
        if tdir.is_dir():
            out += [f"{ptype}/{p.name}" for p in sorted(tdir.iterdir()) if _is_syncthing_conflict(p.name)]
    return out


def conflict_copy(p: Preset, device: str, stamp: str) -> Preset:
    """The same preset content under a new, unique name, so both sides of a conflict survive."""
    new_name = f"{p.name} (conflict {device} {stamp})"
    body = json.loads(p.json_bytes)
    body["name"] = new_name
    self_key = SELF_NAME_KEYS.get(p.type)
    if self_key in body:
        body[self_key] = [new_name] if isinstance(body[self_key], list) else new_name
    body.pop("setting_id", None)
    data = (json.dumps(body, indent=4, ensure_ascii=False) + "\n").encode("utf-8")
    return Preset(p.type, new_name, data, dict(p.info))
