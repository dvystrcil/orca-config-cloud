#!/usr/bin/env python3
"""Print {option key: config type} for every preset option OrcaSlicer defines, as JSON.

    git -C OrcaSlicer show v2.5.3:src/libslic3r/PrintConfig.cpp > PrintConfig.cpp
    python3 tools/gen_option_types.py PrintConfig.cpp > orca_config_cloud/option_types.json

The type says how a value is written in a preset file (orca_config_cloud/ondisk.py): a
vector type (coFloats, coStrings, ...) as a JSON list, a scalar as a string. It is read from
PrintConfigDef's constructor in src/libslic3r/PrintConfig.cpp: every
`this->add("key", coType)` / `add_nullable(...)`, plus the few options it defines in loops.
Each loop is matched against its source text, so a tag that changes one fails here instead
of leaving keys out.
"""

import json
import re
import sys

LITERAL = re.compile(r'this->add(?:_nullable)?\("([A-Za-z0-9_]+)",\s*(co[A-Za-z0-9]+)\)')


def need(src, text):
    if text not in src:
        raise SystemExit(f"gen_option_types: PrintConfig.cpp no longer contains {text!r}: update the generator")


def generate(src: str) -> dict:
    start = src.index("PrintConfigDef::PrintConfigDef()")
    end = src.index("void PrintConfigDef::handle_legacy(")
    body = src[start:end]
    types = {}
    for key, typ in LITERAL.findall(body):
        types.setdefault(key, typ)

    # for (const char* key : {"print_plugin_config_overrides", ...}) { def = this->add(key, coString);
    m = re.search(r'for \(const char\* key : \{([^}]*)\}\) \{\s*def = this->add\(key, coString\);', body)
    if not m:
        need(body, "this->add(key, coString)")
    for key in re.findall(r'"([A-Za-z0-9_]+)"', m.group(1)):
        types[key] = "coString"

    # machine_max_{speed,acceleration,jerk}_<axis> for axes x, y, z, e
    for kind in ("speed", "acceleration", "jerk"):
        need(body, f'this->add("machine_max_{kind}_" + axis.name, coFloats)')
        for axis in "xyze":
            types[f"machine_max_{kind}_{axis}"] = "coFloats"

    # add_belt_remap("gcode_remap_x", ...) -> auto def = this->add(key, coEnum);
    need(body, "auto def = this->add(key, coEnum);")
    for key in re.findall(r'add_belt_remap\("([A-Za-z0-9_]+)"', body):
        types[key] = "coEnum"

    # Filament overrides of extruder options: the same type as the extruder option.
    need(body, "def = this->add_nullable(opt_key, it_opt->second.type);")
    m = re.search(r'const std::vector<std::string> filament_extruder_override_keys = \{(.*?)\};', src, re.S)
    if not m:
        raise SystemExit("gen_option_types: filament_extruder_override_keys not found")
    for key in re.findall(r'"([A-Za-z0-9_]+)"', re.sub(r"//[^\n]*", "", m.group(1))):
        types[key] = types[key[len("filament_"):]]
    return dict(sorted(types.items()))


def main(argv):
    with open(argv[1], encoding="utf-8") as f:
        types = generate(f.read())
    json.dump(types, sys.stdout, indent=0, sort_keys=True)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main(sys.argv)
