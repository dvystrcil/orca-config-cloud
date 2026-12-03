import json
import unittest

from orca_config_cloud.plan import plan
from orca_config_cloud.presets import Preset


def P(name, content="v1", ptype="filament", base_id="GFSL99"):
    body = {"name": name, "filament_settings_id": [name], "nozzle_temperature": [content]}
    return Preset(ptype, name, json.dumps(body, indent=4).encode(), {"base_id": base_id})


def side(*presets):
    return {p.key: p for p in presets}


def base(*presets):
    return {p.key: p.digest() for p in presets}


DEV, STAMP = "laptop", "20261203-031500"
COPY = "filament/A (conflict laptop 20261203-031500)"


class PropagationTest(unittest.TestCase):
    def test_nothing_changed_is_a_noop(self):
        a = P("A")
        r = plan(base(a), side(a), side(a), DEV, STAMP)
        self.assertEqual((r.store_writes, r.store_deletes, r.local_writes, r.local_deletes), ({}, set(), {}, set()))
        self.assertEqual(r.base_after_store, {"filament/A": a.digest()})

    def test_local_edit_is_pushed(self):
        a1, a2 = P("A", "v1"), P("A", "v2")
        r = plan(base(a1), side(a2), side(a1), DEV, STAMP)
        self.assertEqual(r.store_writes, {"filament/A": a2})
        self.assertEqual(r.local_writes, {})
        self.assertEqual(r.base_after_store["filament/A"], a2.digest())

    def test_remote_edit_is_pulled(self):
        a1, a2 = P("A", "v1"), P("A", "v2")
        r = plan(base(a1), side(a1), side(a2), DEV, STAMP)
        self.assertEqual(r.local_writes, {"filament/A": a2})
        self.assertEqual(r.store_writes, {})
        # base moves only once the local write really happened
        self.assertNotIn("filament/A", r.base_after_store)
        self.assertEqual(r.base_after_local["filament/A"], a2.digest())

    def test_new_local_preset_is_pushed_and_new_remote_preset_is_pulled(self):
        a, b = P("A"), P("B")
        r = plan({}, side(a), side(b), DEV, STAMP)
        self.assertEqual(r.store_writes, {"filament/A": a})
        self.assertEqual(r.local_writes, {"filament/B": b})

    def test_same_edit_on_both_sides_is_in_sync(self):
        a1, a2 = P("A", "v1"), P("A", "v2")
        r = plan(base(a1), side(a2), side(a2), DEV, STAMP)
        self.assertEqual((r.store_writes, r.local_writes, r.conflicts), ({}, {}, []))
        self.assertEqual(r.base_after_store["filament/A"], a2.digest())

    def test_info_base_id_change_counts_as_an_edit(self):
        a1, a2 = P("A", base_id="GFSL99"), P("A", base_id="GFSG99")
        r = plan(base(a1), side(a2), side(a1), DEV, STAMP)
        self.assertEqual(r.store_writes, {"filament/A": a2})


class DeleteTest(unittest.TestCase):
    def test_local_delete_of_unchanged_preset_deletes_in_store(self):
        a = P("A")
        r = plan(base(a), {}, side(a), DEV, STAMP)
        self.assertEqual(r.store_deletes, {"filament/A"})
        self.assertIsNone(r.base_after_store["filament/A"])

    def test_remote_delete_of_unchanged_preset_deletes_locally(self):
        a = P("A")
        r = plan(base(a), side(a), {}, DEV, STAMP)
        self.assertEqual(r.local_deletes, {"filament/A"})
        self.assertEqual(r.base_after_local, {"filament/A": None})  # None = forget the base

    def test_deleted_on_both_sides_forgets_the_base(self):
        a = P("A")
        r = plan(base(a), {}, {}, DEV, STAMP)
        self.assertEqual((r.store_deletes, r.local_deletes), (set(), set()))
        self.assertIsNone(r.base_after_store["filament/A"])

    def test_edit_beats_delete_locally_edited(self):
        a1, a2 = P("A", "v1"), P("A", "v2")
        r = plan(base(a1), side(a2), {}, DEV, STAMP)
        self.assertEqual(r.store_writes, {"filament/A": a2})
        self.assertEqual(r.local_deletes, set())

    def test_edit_beats_delete_remotely_edited(self):
        a1, a2 = P("A", "v1"), P("A", "v2")
        r = plan(base(a1), {}, side(a2), DEV, STAMP)
        self.assertEqual(r.local_writes, {"filament/A": a2})
        self.assertEqual(r.store_deletes, set())


class ConflictTest(unittest.TestCase):
    def test_both_edited_keeps_both_versions(self):
        a1, mine, theirs = P("A", "v1"), P("A", "mine"), P("A", "theirs")
        r = plan(base(a1), side(mine), side(theirs), DEV, STAMP)
        # this machine keeps its version under the real name, in the store too
        self.assertEqual(r.store_writes["filament/A"], mine)
        self.assertNotIn("filament/A", r.local_writes)
        # the other version survives as a renamed copy, on both sides
        self.assertEqual(json.loads(r.store_writes[COPY].json_bytes)["nozzle_temperature"], ["theirs"])
        self.assertEqual(r.local_writes[COPY], r.store_writes[COPY])
        self.assertEqual(len(r.conflicts), 1)
        self.assertIn("filament/A", r.conflicts[0])

    def test_both_created_differently_without_base_is_a_conflict(self):
        mine, theirs = P("A", "mine"), P("A", "theirs")
        r = plan({}, side(mine), side(theirs), DEV, STAMP)
        self.assertEqual(r.store_writes["filament/A"], mine)
        self.assertIn(COPY, r.store_writes)
        self.assertEqual(len(r.conflicts), 1)

    def test_nothing_is_ever_lost(self):
        # Every distinct content seen on either side ends up in the store after the plan.
        a1, mine, theirs = P("A", "v1"), P("A", "mine"), P("A", "theirs")
        b1, b2 = P("B", "v1"), P("B", "v2")
        local, remote = side(mine, b2), side(theirs)  # B: edited here, deleted there
        r = plan(base(a1, b1), local, remote, DEV, STAMP)
        store_after = {k: v for k, v in remote.items() if k not in r.store_deletes} | r.store_writes
        def content(p):  # the settings, ignoring the name the preset is filed under
            body = json.loads(p.json_bytes)
            return json.dumps({k: v for k, v in body.items() if k not in ("name", "filament_settings_id")}, sort_keys=True)

        kept = {content(p) for p in store_after.values()}
        for p in list(local.values()) + list(remote.values()):
            self.assertIn(content(p), kept)


if __name__ == "__main__":
    unittest.main()
