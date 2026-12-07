"""AC1: the OrcaCloud sync protocol, as OrcaSlicer v2.5.3 speaks it
(src/slic3r/Utils/OrcaCloudServiceAgent.cpp: sync_pull, sync_push, delete_setting_as)."""

import subprocess
import unittest
import uuid

from tests.server_helpers import ServerCase

PID = str(uuid.uuid4())


def content(name="My PLA", **extra):
    return {"name": name, "type": "filament", "inherits": "Generic PLA @System",
            "nozzle_temperature": "215,215", "version": "2.5.0.3"} | extra


class SyncTest(ServerCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.session = self.login_session()

    def push(self, pid=PID, name="My PLA", body=None, original=None, force=False):
        payload = {"id": pid, "name": name, "content": body or content(name)}
        if original is not None:
            payload["original_updated_time"] = str(original)
        path = "/api/v1/sync/force-push" if force else "/api/v1/sync/push"
        return self.request("POST", path, payload, self.bearer())

    def pull(self, cursor=None):
        path = "/api/v1/sync/pull" + (f"?cursor={cursor}" if cursor is not None else "")
        return self.request("GET", path, headers=self.bearer())

    def git(self, *args):
        return subprocess.run(["git", "--git-dir", str(self.store.repo_dir), *args],
                              capture_output=True, text=True, check=True).stdout

    # -- health and auth --------------------------------------------------------------------
    def test_health_needs_no_token(self):
        st, _ = self.request("GET", "/api/v1/health")
        self.assertEqual(st, 200)

    def test_sync_needs_a_valid_token(self):
        st, _ = self.request("GET", "/api/v1/sync/pull")
        self.assertEqual(st, 401)
        st, _ = self.request("GET", "/api/v1/sync/pull", headers={"Authorization": "Bearer nope"})
        self.assertEqual(st, 401)

    # -- push -------------------------------------------------------------------------------
    def test_create_returns_updated_time_and_commits(self):
        st, body = self.push()
        self.assertEqual(st, 200)
        self.assertEqual(body["updated_time"], self.clock.now)
        self.assertIn("profiles/filament/My PLA.json", self.git("ls-tree", "-r", "--name-only", "main"))

    def test_update_with_matching_time_succeeds(self):
        _, created = self.push()
        self.clock.now += 5
        st, body = self.push(body=content(nozzle_temperature="220,220"), original=created["updated_time"])
        self.assertEqual(st, 200)
        self.assertGreater(body["updated_time"], created["updated_time"])
        self.assertEqual(len(self.git("rev-list", "main").split()), 2)

    def test_update_with_stale_time_is_conflict_minus_1(self):
        _, created = self.push()
        self.push(body=content(nozzle_temperature="220,220"), original=created["updated_time"])
        st, body = self.push(body=content(nozzle_temperature="230,230"), original=created["updated_time"])
        self.assertEqual(st, 409)
        self.assertEqual(body["code"], -1)
        self.assertEqual(body["server_profile"]["id"], PID)
        self.assertGreater(body["server_profile"]["updated_time"], created["updated_time"])

    def test_create_of_existing_id_is_conflict_minus_2(self):
        _, created = self.push()
        st, body = self.push()
        self.assertEqual(st, 409)
        self.assertEqual(body["code"], -2)
        self.assertEqual(body["server_profile"]["id"], PID)
        self.assertEqual(body["server_profile"]["updated_time"], created["updated_time"])

    def test_update_of_deleted_profile_is_conflict_minus_3(self):
        _, created = self.push()
        self.request("DELETE", f"/api/v1/sync/delete?resource=profiles&id={PID}", headers=self.bearer())
        st, body = self.push(body=content(nozzle_temperature="220,220"), original=created["updated_time"])
        self.assertEqual(st, 409)
        self.assertEqual(body["code"], -3)
        self.assertIsNone(body["server_profile"])

    def test_force_push_overwrites_a_conflict(self):
        _, created = self.push()
        self.push(body=content(nozzle_temperature="220,220"), original=created["updated_time"])
        st, _ = self.push(body=content(nozzle_temperature="230,230"), original=created["updated_time"], force=True)
        self.assertEqual(st, 200)
        _, pulled = self.pull()
        self.assertEqual(pulled["upserts"][0]["content"]["nozzle_temperature"], "230,230")

    def test_updated_time_in_content_is_not_stored(self):
        self.push(body=content(updated_time="12345"))
        self.assertNotIn("updated_time", self.store.get(PID)["content"])

    def test_same_second_writes_still_get_distinct_increasing_times(self):
        _, a = self.push()
        _, b = self.push(pid=str(uuid.uuid4()), name="Other PLA")
        self.assertGreater(b["updated_time"], a["updated_time"])

    def test_rename_moves_the_file(self):
        _, created = self.push()
        self.push(name="Renamed PLA", body=content("Renamed PLA"), original=created["updated_time"])
        files = self.git("ls-tree", "-r", "--name-only", "main")
        self.assertIn("Renamed PLA.json", files)
        self.assertNotIn("My PLA.json", files)

    def test_process_and_machine_types_map_to_folders(self):
        self.push(pid=str(uuid.uuid4()), name="0.2 fine", body={"name": "0.2 fine", "type": "print"})
        self.push(pid=str(uuid.uuid4()), name="My printer", body={"name": "My printer", "type": "printer"})
        files = self.git("ls-tree", "-r", "--name-only", "main")
        self.assertIn("profiles/process/0.2 fine.json", files)
        self.assertIn("profiles/machine/My printer.json", files)

    def test_bad_requests_are_400(self):
        st, _ = self.push(pid="not-a-uuid")
        self.assertEqual(st, 400)
        st, _ = self.push(body={"name": "x", "type": "spaceship"})
        self.assertEqual(st, 400)

    # -- pull -------------------------------------------------------------------------------
    def test_full_pull_returns_every_profile(self):
        self.push()
        st, body = self.pull()
        self.assertEqual(st, 200)
        self.assertEqual([u["id"] for u in body["upserts"]], [PID])
        u = body["upserts"][0]
        self.assertEqual(u["name"], "My PLA")
        self.assertEqual(u["content"]["inherits"], "Generic PLA @System")
        self.assertEqual(body["next_cursor"], u["updated_time"])

    def test_pull_with_cursor_returns_only_newer_changes(self):
        self.push()
        _, first = self.pull()
        self.clock.now += 1
        other = str(uuid.uuid4())
        self.push(pid=other, name="Other PLA")
        _, second = self.pull(first["next_cursor"])
        self.assertEqual([u["id"] for u in second["upserts"]], [other])

    def test_pull_with_current_cursor_is_empty_and_keeps_the_cursor(self):
        self.push()
        _, first = self.pull()
        _, again = self.pull(first["next_cursor"])
        self.assertEqual(again["upserts"], [])
        self.assertEqual(again["deletes"], [])
        self.assertEqual(again["next_cursor"], first["next_cursor"])

    # -- delete -----------------------------------------------------------------------------
    def test_delete_shows_in_pull_and_removes_the_file(self):
        self.push()
        _, first = self.pull()
        self.clock.now += 1
        st, _ = self.request("DELETE", f"/api/v1/sync/delete?resource=profiles&id={PID}", headers=self.bearer())
        self.assertEqual(st, 200)
        _, second = self.pull(first["next_cursor"])
        self.assertEqual(second["deletes"], [PID])
        self.assertNotIn("My PLA.json", self.git("ls-tree", "-r", "--name-only", "main"))

    def test_delete_of_unknown_id_is_204(self):
        st, _ = self.request("DELETE", f"/api/v1/sync/delete?resource=profiles&id={uuid.uuid4()}",
                             headers=self.bearer())
        self.assertEqual(st, 204)

    def test_create_after_delete_brings_it_back(self):
        self.push()
        self.request("DELETE", f"/api/v1/sync/delete?resource=profiles&id={PID}", headers=self.bearer())
        st, _ = self.push()
        self.assertEqual(st, 200)
        _, body = self.pull()
        self.assertEqual([u["id"] for u in body["upserts"]], [PID])
        self.assertEqual(body["deletes"], [])

    # -- persistence ------------------------------------------------------------------------
    def test_a_restarted_store_sees_the_same_profiles(self):
        from orca_config_cloud.cloudstore import ProfileStore

        _, created = self.push()
        again = ProfileStore(self.store.repo_dir, clock=self.clock)
        self.assertEqual(again.get(PID)["updated_time"], created["updated_time"])
        self.assertEqual(again.get(PID)["content"]["nozzle_temperature"], "215,215")


class StubEndpointsTest(ServerCase, unittest.TestCase):
    """Endpoints v2.5.3 calls that this server does not implement answer empty, not 404."""

    def test_stubs_answer_an_empty_data_list(self):
        session = self.login_session()
        for path in ("/api/v1/subscriptions", "/api/v1/plugins/subscriptions?include=changelog",
                     "/api/v1/plugins/mine?limit=100&offset=0&include=changelog", "/api/v1/printers"):
            st, body = self.request("GET", path, headers=self.bearer(session))
            self.assertEqual((st, body["data"]), (200, []), path)


if __name__ == "__main__":
    unittest.main()
