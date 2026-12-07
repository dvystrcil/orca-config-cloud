"""tools/gen_option_types.py and the option_types.json it made from OrcaSlicer v2.5.3."""

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gen_option_types", ROOT / "tools" / "gen_option_types.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)

SRC = '''
const std::vector<std::string> filament_extruder_override_keys = {
    // floats
    "filament_retraction_length",
    "filament_wipe",  // a comment with "quotes"
};
PrintConfigDef::PrintConfigDef()
{
    def = this->add("layer_height", coFloat);
    def          = this->add("nozzle_temperature", coInts);
    def = this->add_nullable("retraction_length", coFloats);
    def = this->add("wipe", coBools);
    for (const char* key : {"print_plugin_config_overrides", "filament_plugin_config_overrides"}) {
        def = this->add(key, coString);
    }
            def = this->add("machine_max_speed_" + axis.name, coFloats);
            def = this->add("machine_max_acceleration_" + axis.name, coFloats);
            def = this->add("machine_max_jerk_" + axis.name, coFloats);
        auto def = this->add(key, coEnum);
    add_belt_remap("gcode_remap_x", L("G-code remap X"),
        def = this->add_nullable(opt_key, it_opt->second.type);
}
void PrintConfigDef::handle_legacy(t_config_option_key &opt_key, std::string &value)
{
    def = this->add("not_an_option", coString);
}
'''


class GeneratorTest(unittest.TestCase):
    def test_literal_loop_and_derived_options(self):
        t = gen.generate(SRC)
        self.assertEqual(t["layer_height"], "coFloat")
        self.assertEqual(t["nozzle_temperature"], "coInts")
        self.assertEqual(t["retraction_length"], "coFloats")
        self.assertEqual(t["filament_retraction_length"], "coFloats")
        self.assertEqual(t["filament_wipe"], "coBools")
        self.assertEqual(t["print_plugin_config_overrides"], "coString")
        self.assertEqual(t["machine_max_jerk_e"], "coFloats")
        self.assertEqual(t["gcode_remap_x"], "coEnum")
        self.assertNotIn("not_an_option", t)

    def test_a_changed_loop_fails_loudly(self):
        with self.assertRaises(SystemExit):
            gen.generate(SRC.replace("auto def = this->add(key, coEnum);", ""))


class TableTest(unittest.TestCase):
    def test_the_committed_table_has_the_options_presets_use(self):
        t = json.loads((ROOT / "orca_config_cloud" / "option_types.json").read_text())
        expect = {"inherits": "coString", "filament_settings_id": "coStrings", "print_settings_id": "coString",
                  "compatible_printers": "coStrings", "nozzle_temperature": "coInts", "outer_wall_speed": "coFloats",
                  "printable_area": "coPoints", "print_host": "coString", "filament_retraction_length": "coFloats",
                  "machine_max_speed_x": "coFloats", "filament_extruder_variant": "coStrings"}
        self.assertEqual({k: t.get(k) for k in expect}, expect)
        self.assertGreater(len(t), 800)


if __name__ == "__main__":
    unittest.main()
