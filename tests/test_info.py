import unittest

from orca_config_cloud import presets

# Byte-for-byte what Preset::save_info writes (Orca v2.5.3 src/libslic3r/Preset.cpp:734-758).
ORCA_INFO = (
    "sync_info = update\n"
    "user_id = 1234-abcd\n"
    "setting_id = 6f1c0d2e-0000-0000-0000-000000000000\n"
    "base_id = GFSG99\n"
    "updated_time = 1715564990\n"
)


class InfoFileTest(unittest.TestCase):
    def test_parses_orca_info_file(self):
        info = presets.parse_info(ORCA_INFO)
        self.assertEqual(info["base_id"], "GFSG99")
        self.assertEqual(info["setting_id"], "6f1c0d2e-0000-0000-0000-000000000000")
        self.assertEqual(info["updated_time"], "1715564990")
        self.assertEqual(info["sync_info"], "update")

    def test_empty_values_and_null_are_empty(self):
        # Preset::load_info treats the literal "null" as empty for setting_id/base_id.
        info = presets.parse_info("user_id = \nsetting_id = null\nbase_id = null\n")
        self.assertEqual(info["user_id"], "")
        self.assertEqual(info["setting_id"], "")
        self.assertEqual(info["base_id"], "")

    def test_portable_info_keeps_only_base_id(self):
        # user_id / setting_id / updated_time / sync_info are this machine's cloud bookkeeping;
        # base_id names the system parent preset and is the same everywhere.
        self.assertEqual(presets.portable_info(presets.parse_info(ORCA_INFO)), {"base_id": "GFSG99"})

    def test_render_info_matches_orca_layout(self):
        text = presets.render_info({"base_id": "GFSG99"})
        self.assertEqual(
            text,
            "sync_info = \nuser_id = \nsetting_id = \nbase_id = GFSG99\nupdated_time = 0\n",
        )
        # and Orca's reader (and ours) reads it back
        self.assertEqual(presets.parse_info(text)["base_id"], "GFSG99")

    def test_local_info_merge_keeps_this_machines_cloud_ids(self):
        local = presets.parse_info(ORCA_INFO)
        merged = presets.merge_info(local, {"base_id": "GFSL99"})
        self.assertEqual(merged["base_id"], "GFSL99")
        self.assertEqual(merged["setting_id"], local["setting_id"])
        self.assertEqual(merged["user_id"], local["user_id"])


if __name__ == "__main__":
    unittest.main()
