"""What a user preset actually changes from its system parent.

A synced profile holds only the values that differ from the parent named in `inherits`
(PresetCollection::get_differed_values_to_update, src/libslic3r/Preset.cpp), plus a few the
client always sends. To show "what did I change, and from what", resolve the parent through
Orca's own system profiles:

    <share>/OrcaSlicer/profiles/<Vendor>/{filament,process,machine}/**.json

Each file has a `name` and may have `inherits`; `renamed_from` lists old names (";"-separated)
that still resolve to it, so presets made on an older Orca keep their parent. Base presets such as `fdm_filament_common`
exist once per vendor, so the chain is followed inside the vendor first, then anywhere (a
vendor preset can inherit from the shared OrcaFilamentLibrary).

Point it at `resources/profiles` from the OrcaSlicer source tag you run: the flatpak ships each
vendor as a binary `<Vendor>.opc` cache instead of JSON, which this does not read.

Value formats differ: profile files hold JSON lists (["210", "215"]) while the cloud holds
Orca's serialized string ("210,215" for numbers, "\"a\";\"b\"" for strings).
"""

from __future__ import annotations

import json
from pathlib import Path

FOLDERS = ("filament", "process", "machine")
IOT_TO_FOLDER = {"filament": "filament", "print": "process", "printer": "machine"}

# Keys that are bookkeeping, not settings (Preset.hpp BBL_JSON_KEY_* / ORCA_JSON_KEY_*).
META_KEYS = {"name", "type", "inherits", "renamed_from", "version", "base_id", "setting_id", "filament_id",
             "user_id", "updated_time", "created_time", "from", "instantiation", "is_custom_defined",
             "filament_settings_id", "print_settings_id", "printer_settings_id"}


def _escape_cstyle(s: str) -> str:
    """escape_string_cstyle (src/libslic3r/Config.cpp): what serialize() does to each string."""
    return s.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace('"', '\\"')


def values_equal(a, b) -> bool:
    """Is a user value (serialized string, or a JSON list from a file) the same setting as a
    system profile value (JSON list or string)?"""
    if isinstance(a, list) or not isinstance(b, list):
        return a == b or str(a) == str(b)
    candidates = {",".join(map(str, b)), ";".join(f'"{_escape_cstyle(str(x))}"' for x in b)}
    if len(b) == 1:
        candidates.add(str(b[0]))
    return a in candidates


class SystemProfiles:
    def __init__(self, root, require=False):
        self.root = Path(root)
        self._by_vendor = {}  # (vendor, folder, name) -> data
        self._by_name = {}  # (folder, name) -> [vendor, ...]
        self._aliases = {}  # (folder, old name) -> [(vendor, current name), ...]
        self._by_setting_id = {}  # (folder, setting_id) -> name
        if self.root.is_dir():
            self._index()
        if require and not self._by_vendor:
            raise ValueError(
                f"{self.root}: no JSON system presets found. Use resources/profiles from the OrcaSlicer "
                f"source tag you run (the flatpak ships binary .opc caches instead).")

    def _index(self):
        for vendor_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
            for folder in FOLDERS:
                base = vendor_dir / folder
                if not base.is_dir():
                    continue
                for path in sorted(base.rglob("*.json")):
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    name = data.get("name") if isinstance(data, dict) else None
                    if not name:
                        continue
                    self._by_vendor[(vendor_dir.name, folder, name)] = data
                    self._by_name.setdefault((folder, name), []).append(vendor_dir.name)
                    if data.get("setting_id"):
                        self._by_setting_id.setdefault((folder, data["setting_id"]), name)
                    for old in str(data.get("renamed_from") or "").split(";"):
                        if old.strip():
                            self._aliases.setdefault((folder, old.strip()), []).append((vendor_dir.name, name))

    def __len__(self):
        return len(self._by_vendor)

    def find(self, folder, name, vendor=None):
        """(vendor, data) for a system preset, or None."""
        if vendor and (vendor, folder, name) in self._by_vendor:
            return vendor, self._by_vendor[(vendor, folder, name)]
        vendors = self._by_name.get((folder, name))
        if vendors:
            return vendors[0], self._by_vendor[(vendors[0], folder, name)]
        renamed = self._aliases.get((folder, name))
        if renamed:
            alias_vendor, current = next((r for r in renamed if r[0] == vendor), renamed[0])
            return alias_vendor, self._by_vendor[(alias_vendor, folder, current)]
        return None

    def parent_name(self, folder, inherits, base_id=""):
        """The system preset a user preset really inherits from. A parent removed upstream
        is found by `base_id`, the setting_id of the parent it was made from; real
        OrcaSlicer 2.5.3 re-parents such presets the same way."""
        if inherits and self.find(folder, inherits):
            return inherits
        return self._by_setting_id.get((folder, base_id)) if base_id else None

    def effective(self, folder, name):
        """(values, sources): every key the system preset ends up with, and which preset in
        the chain set it. ({}, {}) if the preset is unknown."""
        chain, vendor, seen = [], None, set()
        found = self.find(folder, name)
        while found and len(chain) < 32:
            vendor, data = found
            if (vendor, data["name"]) in seen:
                break
            seen.add((vendor, data["name"]))
            chain.append(data)
            parent = data.get("inherits")
            found = self.find(folder, parent, vendor) if parent else None
        values, sources = {}, {}
        for data in reversed(chain):  # root first, so children win
            for k, v in data.items():
                if k in META_KEYS:
                    continue
                values[k], sources[k] = v, data["name"]
        return values, sources


def compute_overrides(content: dict, ptype: str, system: SystemProfiles | None) -> list:
    """One row per setting the preset stores: its value, the parent's value, and whether it
    differs ("changed"), matches ("same": the client sends a few keys regardless), has no
    parent value ("new") or the parent could not be found ("unresolved")."""
    folder = IOT_TO_FOLDER.get(ptype, ptype)
    parent = content.get("inherits") or ""
    values, sources = {}, {}
    if system and parent:
        real = system.parent_name(folder, parent, content.get("base_id") or "")
        if real:
            values, sources = system.effective(folder, real)
    # No parent: a root preset, every value is its own. A named parent that is not found: unknown.
    resolved = bool(values) or not parent
    rows = []
    for key in sorted(k for k in content if k not in META_KEYS):
        value = content[key]
        if not resolved:
            status, pv, src = "unresolved", None, None
        elif key not in values:
            status, pv, src = "new", None, None
        else:
            pv, src = values[key], sources[key]
            status = "same" if values_equal(value, pv) else "changed"
        rows.append({"key": key, "value": value, "parent_value": pv, "parent_source": src, "status": status})
    order = {"changed": 0, "new": 1, "unresolved": 2, "same": 3}
    rows.sort(key=lambda r: (order[r["status"]], r["key"]))
    return rows
