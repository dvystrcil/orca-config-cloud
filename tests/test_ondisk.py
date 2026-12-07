"""Cloud profile content -> the preset file OrcaSlicer 2.5.3 writes for it (#9: the server
keeps presets/ up to date for vt350). Golden files in tests/fixtures/ondisk/."""

import json
import unittest
from pathlib import Path

from orca_config_cloud.ondisk import render, to_file_value, unescape_strings_cstyle
from orca_config_cloud.overrides import SystemProfiles

FIX = Path(__file__).parent / "fixtures" / "ondisk"


def cloud(name):
    return json.loads((FIX / "cloud" / f"{name}.json").read_text(encoding="utf-8"))


def expected(folder, name):
    base = FIX / "expected" / folder / name
    return Path(f"{base}.json").read_bytes(), Path(f"{base}.info").read_bytes()


class GoldenTest(unittest.TestCase):
    system = SystemProfiles(FIX / "profiles", require=True)

    def check(self, fixture, folder, name, system=system):
        got = render(cloud(fixture), folder, name, system)
        want = expected(folder, name)
        self.assertEqual(got[0].decode(), want[0].decode())
        self.assertEqual(got[1], want[1])

    def test_child_filament_is_the_diff_from_its_parent_in_orca_file_form(self):
        # Lists for vectors, strings unescaped, values equal to the parent dropped, the
        # extruder variant always kept, tab indent, sorted keys, header fields.
        self.check("filament-My PLA", "filament", "My PLA")

    def test_base_id_comes_from_the_parent_when_the_content_has_none(self):
        self.check("process-Fine", "process", "0.20mm Fine")

    def test_unresolvable_parent_writes_the_content_alone(self):
        self.check("machine-My Printer", "machine", "My Printer")

    def test_root_preset_is_written_whole_with_its_filament_id(self):
        self.check("filament-Root", "filament", "My Root PLA")

    def test_without_system_profiles_nothing_is_dropped(self):
        data, info = render(cloud("filament-My PLA"), "filament", "My PLA", None)
        body = json.loads(data)
        self.assertEqual(body["pressure_advance"], ["0.02"])
        self.assertEqual(body["filament_retraction_length"], ["nil"])
        self.assertEqual(body["inherits"], "Generic PLA @System")
        self.assertEqual(info, b"base_id = GFSL99\n")


class ParentTest(unittest.TestCase):
    system = SystemProfiles(FIX / "profiles", require=True)

    def inherits(self, parent, **extra):
        content = {"name": "X", "type": "filament", "inherits": parent, "version": "2.5.0.3",
                   "nozzle_temperature": "230"} | extra
        data, info = render(content, "filament", "X", self.system)
        return json.loads(data)["inherits"], info.decode()

    def test_a_renamed_parent_is_written_under_its_current_name(self):
        self.assertEqual(self.inherits("Generic PLA Classic"), ("Generic PLA @System", "base_id = GFSL99\n"))

    def test_a_removed_vendor_generic_falls_back_to_the_library_generic_like_orca(self):
        # PresetCollection::find_preset2: "<Vendor> Generic PLA" -> "Generic PLA @System".
        self.assertEqual(self.inherits("Elegoo Generic PLA"), ("Generic PLA @System", "base_id = GFSL99\n"))

    def test_a_parent_found_only_by_base_id(self):
        self.assertEqual(self.inherits("Gone Away PLA", base_id="GFSL99"), ("Generic PLA @System", "base_id = GFSL99\n"))

    def test_a_parent_not_found_at_all_is_kept_as_given(self):
        self.assertEqual(self.inherits("Gone Away PLA"), ("Gone Away PLA", "base_id = \n"))


class ValueTest(unittest.TestCase):
    def test_vector_and_scalar_values(self):
        self.assertEqual(to_file_value("nozzle_temperature", "210,215"), ["210", "215"])
        self.assertEqual(to_file_value("compatible_printers", ""), [])
        self.assertEqual(to_file_value("filament_settings_id", '""'), [""])
        self.assertEqual(to_file_value("filament_notes", "a,b"), ["a,b"])  # one string with a comma
        self.assertEqual(to_file_value("layer_height", "0.2"), "0.2")
        self.assertEqual(to_file_value("machine_start_gcode", 'G28\\nM117 \\"hi\\"'), 'G28\nM117 "hi"')
        self.assertEqual(to_file_value("extruder_printable_area", "0x0,1x1#2x2,3x3"), ["0x0,1x1", "2x2,3x3"])
        self.assertEqual(to_file_value("a_key_orca_does_not_define", "1,2"), "1,2")
        self.assertEqual(to_file_value("nozzle_temperature", ["210"]), ["210"])  # already a list

    def test_unescape_strings_matches_orca(self):
        self.assertEqual(unescape_strings_cstyle('"a b";c;"d\\"e\\\\f\\ng"'), ["a b", "c", 'd"e\\f\ng'])
        self.assertEqual(unescape_strings_cstyle(""), [])
        self.assertEqual(unescape_strings_cstyle('"";""'), ["", ""])


if __name__ == "__main__":
    unittest.main()
