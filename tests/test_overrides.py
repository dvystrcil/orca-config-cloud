"""AC4: the overrides view resolves `inherits` through Orca's system profiles directory
(<share>/OrcaSlicer/profiles/<Vendor>/{filament,process,machine}/**.json) and lists only the
keys a user preset changes."""

import json
import tempfile
import unittest
import uuid
from pathlib import Path

from orca_config_cloud.overrides import SystemProfiles, compute_overrides, values_equal
from tests.server_helpers import ServerCase


def write(root, rel, data):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data))


def make_profiles(root):
    # Each vendor has its own base of the same name: lookups must stay inside the vendor.
    write(root, "Acme/filament/fdm_filament_common.json",
          {"name": "fdm_filament_common", "nozzle_temperature": ["200"], "fan_min_speed": ["20"],
           "filament_type": ["PLA"], "instantiation": "false"})
    write(root, "Acme/filament/base/fdm_filament_pla.json",
          {"name": "fdm_filament_pla", "inherits": "fdm_filament_common", "nozzle_temperature": ["210"]})
    write(root, "Acme/filament/Acme PLA.json",
          {"name": "Acme PLA", "inherits": "fdm_filament_pla", "fan_min_speed": ["30"],
           "filament_start_gcode": ["; start\nG1"]})
    write(root, "Aaa/filament/fdm_filament_common.json",
          {"name": "fdm_filament_common", "nozzle_temperature": ["999"]})
    # The shared filament library: a vendor preset can inherit from it.
    write(root, "OrcaFilamentLibrary/filament/Generic PETG @System.json",
          {"name": "Generic PETG @System", "setting_id": "GFSG99", "nozzle_temperature": ["240"]})
    write(root, "Acme/filament/Acme PETG.json", {"name": "Acme PETG", "inherits": "Generic PETG @System"})
    # Orca follows old names through renamed_from, a ";"-separated list.
    write(root, "Acme/filament/Acme ASA @System.json",
          {"name": "Acme ASA @System", "renamed_from": "Acme ASA;Acme ASA old", "nozzle_temperature": ["250"]})
    write(root, "Acme.json", {"name": "Acme", "version": "1"})  # vendor index: not a preset


class ValuesEqualTest(unittest.TestCase):
    def test_serialized_strings_match_json_lists(self):
        self.assertTrue(values_equal("210", ["210"]))
        self.assertTrue(values_equal("210,215", ["210", "215"]))
        self.assertTrue(values_equal('"; start\\nG1"', ["; start\nG1"]))
        self.assertTrue(values_equal('"a b";"c"', ["a b", "c"]))
        self.assertFalse(values_equal('"a b","c"', ["a b", "c"]))
        self.assertTrue(values_equal("0", "0"))
        self.assertFalse(values_equal("215", ["210"]))
        self.assertTrue(values_equal(["210"], ["210"]))


class PerExtruderTest(unittest.TestCase):
    """Orca stretches a parent's single value to the child's extruder count
    (extend_parent_extruders_to_child in PresetBundle), so "x,x,x" equals ["x"]."""

    def test_repeated_parent_value_is_the_same(self):
        self.assertTrue(values_equal("nil,nil,nil,nil,nil,nil", ["nil"]))
        self.assertTrue(values_equal("40,40,40", ["40"]))
        self.assertTrue(values_equal('"PLA";"PLA"', ["PLA"]))
        self.assertTrue(values_equal(["nil", "nil"], ["nil"]))

    def test_a_different_value_on_any_extruder_is_a_change(self):
        self.assertFalse(values_equal("40,40,40,40,40,40", ["100"]))
        self.assertFalse(values_equal("40,40,41", ["40"]))
        self.assertFalse(values_equal("0.9467,0.9467", ["1"]))
        self.assertFalse(values_equal(["40", "41"], ["40"]))

    def test_a_multi_value_parent_is_compared_element_by_element(self):
        self.assertTrue(values_equal("10,18", ["10", "18"]))
        self.assertFalse(values_equal("47,47,47", ["10", "18", "21"]))

    def test_a_plain_string_with_commas_is_not_split(self):
        self.assertFalse(values_equal("a,a", "a"))


class OverridesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        make_profiles(self._tmp.name)
        self.sp = SystemProfiles(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_effective_values_follow_the_chain_inside_the_vendor(self):
        values, sources = self.sp.effective("filament", "Acme PLA")
        self.assertEqual(values["nozzle_temperature"], ["210"])
        self.assertEqual(sources["nozzle_temperature"], "fdm_filament_pla")
        self.assertEqual(values["fan_min_speed"], ["30"])
        self.assertEqual(sources["fan_min_speed"], "Acme PLA")
        self.assertEqual(values["filament_type"], ["PLA"])

    def test_chain_can_reach_the_filament_library(self):
        values, sources = self.sp.effective("filament", "Acme PETG")
        self.assertEqual(values["nozzle_temperature"], ["240"])
        self.assertEqual(sources["nozzle_temperature"], "Generic PETG @System")

    def test_old_names_resolve_through_renamed_from(self):
        for old in ("Acme ASA", "Acme ASA old"):
            values, sources = self.sp.effective("filament", old)
            self.assertEqual(values["nozzle_temperature"], ["250"], old)
            self.assertEqual(sources["nozzle_temperature"], "Acme ASA @System")

    def test_a_removed_parent_resolves_through_base_id(self):
        # Seen on real OrcaSlicer 2.5.3: presets inheriting the removed "Elegoo Generic PETG"
        # loaded under "Generic PETG @System", the system preset whose setting_id is their base_id.
        rows = compute_overrides({"inherits": "Elegoo Generic PETG", "base_id": "GFSG99",
                                  "nozzle_temperature": "245"}, "filament", self.sp)
        self.assertEqual(rows[0]["status"], "changed")
        self.assertEqual(rows[0]["parent_source"], "Generic PETG @System")

    def test_a_real_name_wins_over_an_alias(self):
        write(self._tmp.name, "Zed/filament/Acme ASA.json", {"name": "Acme ASA", "nozzle_temperature": ["1"]})
        values, _ = SystemProfiles(self._tmp.name).effective("filament", "Acme ASA")
        self.assertEqual(values["nozzle_temperature"], ["1"])

    def test_overrides_list_only_changed_keys(self):
        user = {"name": "My PLA", "type": "filament", "inherits": "Acme PLA", "version": "2.5.0.3",
                "base_id": "X1", "nozzle_temperature": "215", "fan_min_speed": "30", "brand_new_key": "1"}
        rows = compute_overrides(user, "filament", self.sp)
        by_key = {r["key"]: r for r in rows}
        self.assertEqual(by_key["nozzle_temperature"]["status"], "changed")
        self.assertEqual(by_key["nozzle_temperature"]["parent_value"], ["210"])
        self.assertEqual(by_key["nozzle_temperature"]["parent_source"], "fdm_filament_pla")
        self.assertEqual(by_key["fan_min_speed"]["status"], "same")
        self.assertEqual(by_key["brand_new_key"]["status"], "new")
        for meta in ("name", "type", "inherits", "version", "base_id"):
            self.assertNotIn(meta, by_key)

    def test_a_dir_without_json_presets_is_refused(self):
        # The flatpak ships <Vendor>.opc binary caches, not JSON: indexing it finds nothing.
        empty = Path(self._tmp.name) / "opc-only"
        (empty / "Acme").mkdir(parents=True)
        (empty / "Acme.opc").write_bytes(b"ZCRO")
        with self.assertRaises(ValueError) as cm:
            SystemProfiles(empty, require=True)
        self.assertIn("resources/profiles", str(cm.exception))

    def test_a_root_preset_owns_every_value(self):
        rows = compute_overrides({"inherits": "", "nozzle_temperature": "215"}, "filament", self.sp)
        self.assertEqual(rows[0]["status"], "new")

    def test_unknown_parent_marks_everything_unresolved(self):
        rows = compute_overrides({"inherits": "Nope", "nozzle_temperature": "215"}, "filament", self.sp)
        self.assertEqual(rows[0]["status"], "unresolved")


class OverridesPageTest(ServerCase, unittest.TestCase):
    def setUp(self):
        self._ptmp = tempfile.TemporaryDirectory()
        make_profiles(self._ptmp.name)
        self.profiles_dir = self._ptmp.name
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self._ptmp.cleanup()

    def test_preset_page_shows_overrides_with_parent_values(self):
        session = self.login_session()
        pid = str(uuid.uuid4())
        self.request("POST", "/api/v1/sync/push", {"id": pid, "name": "My PLA", "content": {
            "name": "My PLA", "type": "filament", "inherits": "Acme PLA", "nozzle_temperature": "215"}},
            self.bearer(session))
        st, html = self.request("GET", f"/preset?id={pid}", headers=self.basic(), raw=True)
        self.assertEqual(st, 200)
        self.assertIn("nozzle_temperature", html)
        self.assertIn("fdm_filament_pla", html)
        self.assertIn('class="override changed"', html)

    def test_preset_page_says_when_the_parent_is_missing(self):
        session = self.login_session()
        pid = str(uuid.uuid4())
        self.request("POST", "/api/v1/sync/push", {"id": pid, "name": "Old PLA", "content": {
            "name": "Old PLA", "type": "filament", "inherits": "Gone PLA", "nozzle_temperature": "215"}},
            self.bearer(session))
        _, html = self.request("GET", f"/preset?id={pid}", headers=self.basic(), raw=True)
        self.assertIn("Gone PLA", html)
        self.assertIn("not in the system profiles", html)


if __name__ == "__main__":
    unittest.main()
