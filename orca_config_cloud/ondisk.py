"""A synced profile as the preset file OrcaSlicer itself would write for it.

The server stores what Orca syncs: `content`, the values that differ from the system parent,
each serialized as one string ("210,215", "\"a\";\"b\""). The `presets/` tree that vt350's
import_presets.py reads (and that the old sync tool wrote) holds Orca's on-disk preset files
instead. This turns one into the other the way OrcaSlicer v2.5.3 does when it pulls a profile:

1. OrcaCloudServiceAgent::get_user_presets (src/slic3r/Utils/OrcaCloudServiceAgent.cpp) passes
   the content as a {key: string} map to PresetCollection::load_user_preset
   (src/libslic3r/Preset.cpp). That deserializes each value into its config option, lays the
   result over the parent named in `inherits` (resolved through `renamed_from`, and the name
   rewritten to the parent's current one: Preset::normalize_inherits), and takes base_id from
   the content or, failing that, from the parent's setting_id.
2. PresetCollection::save_user_presets -> Preset::save(&parent_config) writes only the options
   that differ from the parent, plus the extruder variant keys, through
   ConfigBase::save_to_json (src/libslic3r/Config.cpp): "version", "name" and "from": "User"
   first, every vector option as a JSON list of vserialize() strings, every scalar as its
   serialize() string (a plain string option unescaped), all keys sorted (nlohmann::json), and
   `dump(1, '\\t')`: one tab per level, then a newline. A preset with no parent is written whole.
3. Preset::save_info writes the .info. The store keeps only its portable field, `base_id`,
   exactly as the old sync tool did (store.py): "base_id = <id>\\n".

Which options are vectors comes from option_types.json, generated from
src/libslic3r/PrintConfig.cpp at v2.5.3 (tools/gen_option_types.py).

Without system profiles, or when the parent can't be found even by base_id, the file is
written from the content alone: every key the content has, converted the same way, with
`inherits` and base_id as the content gives them. That is the parent's diff as Orca last
pushed it, so the only difference from Orca's own file is that values equal to the parent are
not dropped. (Orca itself skips loading a preset whose parent it can't find; the store still
gets the file, so vt350 keeps seeing the preset.)

Not reproduced: Orca's "nil" filling for multi-extruder per-variant values that equal the
parent (ConfigOptionVector::set_with_nil); a key Orca no longer defines is kept as its
string rather than dropped.
"""

from __future__ import annotations

import json
from pathlib import Path

from .overrides import SystemProfiles

OPTION_TYPES = json.loads((Path(__file__).with_name("option_types.json")).read_text(encoding="utf-8"))

# Keys that are cloud or file bookkeeping, not options. "version", "name" and "from" are
# written as the file's header; the rest go to the .info or nowhere.
NOT_OPTIONS = {"version", "name", "from", "type", "updated_time", "created_time", "setting_id", "user_id",
               "base_id", "filament_id"}

# Preset::get_extruder_names_and_keysets: always written, even when equal to the parent.
ALWAYS_WRITTEN = {
    "filament": ("filament_extruder_variant",),
    "process": ("print_extruder_id", "print_extruder_variant"),
    "machine": ("printer_extruder_id", "printer_extruder_variant"),
}


def unescape_string_cstyle(s: str) -> str:
    """unescape_string_cstyle (src/libslic3r/Config.cpp)."""
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            i += 1
            c = {"r": "\r", "n": "\n"}.get(s[i], s[i])
        out.append(c)
        i += 1
    return "".join(out)


def unescape_strings_cstyle(s: str) -> list:
    """unescape_strings_cstyle (src/libslic3r/Config.cpp): '"a b";c' -> ["a b", "c"]."""
    out, i, n = [], 0, len(s)
    if not s:
        return out
    while True:
        while i < n and s[i] in " \t":
            i += 1
        if i == n:
            return out
        buf = []
        if s[i] == '"':
            i += 1
            while i < n and s[i] != '"':
                c = s[i]
                if c == "\\" and i + 1 < n:
                    i += 1
                    c = {"r": "\r", "n": "\n"}.get(s[i], s[i])
                buf.append(c)
                i += 1
            i += 1  # the closing quote
        else:
            while i < n and s[i] != ";":
                buf.append(s[i])
                i += 1
        out.append("".join(buf))
        while i < n and s[i] in " \t":
            i += 1
        if i >= n:
            return out
        i += 1  # the ';'


def to_file_value(key: str, value):
    """One synced value as save_to_json writes it: a list of strings for a vector option,
    a string for a scalar."""
    otype = OPTION_TYPES.get(key)
    if not isinstance(value, str):  # not from Orca's serializer: keep its shape
        return [str(v) for v in value] if isinstance(value, list) else str(value)
    if otype is None:
        return value
    if otype == "coStrings":
        return unescape_strings_cstyle(value)
    if otype == "coPointsGroups":
        return value.split("#") if value else []
    if otype.endswith("s"):
        return value.split(",") if value else []
    if otype == "coString":
        return unescape_string_cstyle(value)
    return value


def _parent_file_value(key: str, value):
    """A system profile value in the shape Orca's parsed config has: system profiles store
    some scalars as one-element lists and some vectors as strings."""
    otype = OPTION_TYPES.get(key)
    if otype is None:
        return value
    if otype.endswith("s") and not isinstance(value, list):
        return to_file_value(key, str(value))
    if not otype.endswith("s") and isinstance(value, list):
        return str(value[0]) if len(value) == 1 else value
    return [str(v) for v in value] if isinstance(value, list) else str(value)


def render(content: dict, folder: str, name: str, system: SystemProfiles | None = None):
    """(json bytes, info bytes) for presets/<folder>/<name>.json and .info."""
    inherits = content.get("inherits") or ""
    base_id = str(content.get("base_id") or "")
    parent_values = None
    if system is not None and inherits:
        real = system.parent_name(folder, inherits, base_id)
        found = system.find(folder, real) if real else None
        if found:
            _, data = found
            inherits = data["name"]
            base_id = base_id or str(data.get("setting_id") or "")
            parent_values, _ = system.effective(folder, inherits)

    body = {}
    for key, value in content.items():
        if key in NOT_OPTIONS:
            continue
        body[key] = to_file_value(key, value)
    if "inherits" in body or inherits:
        body["inherits"] = inherits
    if parent_values is not None:
        for key in [k for k in body if k != "inherits" and k in parent_values]:
            if body[key] == _parent_file_value(key, parent_values[key]):
                del body[key]
        for key in ALWAYS_WRITTEN.get(folder, ()):
            if key not in body and key in parent_values:
                body[key] = _parent_file_value(key, parent_values[key])
    if folder == "filament" and not inherits and content.get("filament_id"):
        body["filament_id"] = str(content["filament_id"])  # Preset::save: a root filament keeps its id
    body["version"] = str(content.get("version") or "")
    body["name"] = name
    body["from"] = "User"
    data = (json.dumps(body, indent="\t", sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    info = f"base_id = {base_id}\n".encode("utf-8")
    return data, info
