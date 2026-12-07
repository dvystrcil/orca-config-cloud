"""AC3: the web UI lists presets, shows each one's history, diffs versions and reverts."""

import unittest
import urllib.parse
import uuid

from orca_config_cloud.web import diff_contents
from tests.server_helpers import ServerCase

PID = str(uuid.uuid4())


class DiffTest(unittest.TestCase):
    def test_key_level_diff(self):
        rows = diff_contents({"a": "1", "b": "2", "c": "3"}, {"a": "1", "b": "20", "d": "4"})
        self.assertEqual(rows, [("b", "2", "20", "changed"), ("c", "3", None, "removed"),
                                ("d", None, "4", "added")])


class WebHistoryTest(ServerCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.session = self.login_session()
        base = {"name": "My PLA", "type": "filament", "inherits": "Generic PLA @System"}
        _, v1 = self.request("POST", "/api/v1/sync/push",
                             {"id": PID, "name": "My PLA", "content": base | {"nozzle_temperature": "215"}}, self.bearer())
        self.clock.now += 60
        _, v2 = self.request("POST", "/api/v1/sync/push",
                             {"id": PID, "name": "My PLA", "content": base | {"nozzle_temperature": "225"},
                              "original_updated_time": str(v1["updated_time"])}, self.bearer())
        self.v2 = v2

    def get(self, path, auth=True):
        return self.request("GET", path, headers=self.basic() if auth else None, raw=True)

    def test_orca_cloud_pane_gets_a_page_not_a_401(self):
        # OrcaSlicer's home page loads {cloud}/auth/handoff?next=/app/profiles in a WebView.
        st, html = self.request("GET", "/auth/handoff?next=%2Fapp%2Fprofiles", raw=True)
        self.assertEqual(st, 200)
        self.assertIn('href="/"', html)

    def test_ui_needs_a_login(self):
        st, _ = self.get("/", auth=False)
        self.assertEqual(st, 401)
        st, _ = self.request("GET", "/", headers=self.basic(password="wrong"), raw=True)
        self.assertEqual(st, 401)

    def test_index_lists_presets_by_type(self):
        st, html = self.get("/")
        self.assertEqual(st, 200)
        self.assertIn("My PLA", html)
        self.assertIn("filament", html.lower())

    def test_preset_page_shows_two_versions(self):
        st, html = self.get(f"/preset?id={PID}&tab=history")
        self.assertEqual(st, 200)
        self.assertEqual(html.count('class="version"'), 2)

    def test_preset_page_has_tabs_with_counts(self):
        _, html = self.get(f"/preset?id={PID}")
        self.assertIn('role="tablist"', html)
        self.assertIn(f'href="/preset?id={PID}&amp;tab=overrides"', html)
        self.assertIn(f'href="/preset?id={PID}&amp;tab=history"', html)
        self.assertIn("History (2)", html)

    def test_overrides_is_the_default_tab_and_hides_history(self):
        _, html = self.get(f"/preset?id={PID}")
        self.assertIn('<table class="overrides"', html)
        self.assertNotIn('class="version"', html)
        self.assertIn('aria-selected="true">Overrides', html)

    def test_history_tab_hides_overrides(self):
        _, html = self.get(f"/preset?id={PID}&tab=history")
        self.assertNotIn('<table class="overrides"', html)
        self.assertIn('aria-selected="true">History', html)

    def test_unknown_tab_falls_back_to_overrides(self):
        _, html = self.get(f"/preset?id={PID}&tab=nope")
        self.assertIn('<table class="overrides"', html)

    def test_history_api_and_diff_between_versions(self):
        st, hist = self.request("GET", f"/ui/api/history?id={PID}", headers=self.basic())
        self.assertEqual(st, 200)
        self.assertEqual(len(hist), 2)
        new, old = hist[0]["commit"], hist[1]["commit"]
        q = urllib.parse.urlencode({"a": f"{old}:{PID}", "b": f"{new}:{PID}"})
        st, html = self.get(f"/diff?{q}")
        self.assertEqual(st, 200)
        self.assertIn("nozzle_temperature", html)
        self.assertIn("215", html)
        self.assertIn("225", html)

    def test_diff_between_two_presets(self):
        other = str(uuid.uuid4())
        self.request("POST", "/api/v1/sync/push",
                     {"id": other, "name": "Other PLA",
                      "content": {"name": "Other PLA", "type": "filament", "nozzle_temperature": "200"}}, self.bearer())
        q = urllib.parse.urlencode({"a": f"HEAD:{PID}", "b": f"HEAD:{other}"})
        st, html = self.get(f"/diff?{q}")
        self.assertEqual(st, 200)
        self.assertIn("200", html)

    def test_revert_writes_the_old_version_as_a_new_one_that_orca_pulls(self):
        _, hist = self.request("GET", f"/ui/api/history?id={PID}", headers=self.basic())
        old = hist[1]["commit"]
        _, before = self.request("GET", "/api/v1/sync/pull", headers=self.bearer())
        self.clock.now += 60
        st, landed = self.request("POST", "/revert", f"id={PID}&commit={old}",
                                  {**self.basic(), "Content-Type": "application/x-www-form-urlencoded"}, raw=True)
        self.assertIn(st, (200, 303))
        # urllib follows the 303: the revert lands back on the history tab.
        self.assertIn('aria-selected="true">History', landed)
        _, after = self.request("GET", f"/api/v1/sync/pull?cursor={before['next_cursor']}", headers=self.bearer())
        self.assertEqual(len(after["upserts"]), 1)
        self.assertEqual(after["upserts"][0]["content"]["nozzle_temperature"], "215")
        self.assertGreater(after["upserts"][0]["updated_time"], self.v2["updated_time"])
        _, hist2 = self.request("GET", f"/ui/api/history?id={PID}", headers=self.basic())
        self.assertEqual(len(hist2), 3)

    def test_revert_needs_post_and_login(self):
        st, _ = self.request("POST", "/revert", f"id={PID}&commit=HEAD",
                             {"Content-Type": "application/x-www-form-urlencoded"}, raw=True)
        self.assertEqual(st, 401)

    def test_cross_site_revert_is_refused(self):
        _, hist = self.request("GET", f"/ui/api/history?id={PID}", headers=self.basic())
        st, _ = self.request("POST", "/revert", f"id={PID}&commit={hist[1]['commit']}",
                             {**self.basic(), "Origin": "http://evil.example",
                              "Content-Type": "application/x-www-form-urlencoded"}, raw=True)
        self.assertEqual(st, 403)
        self.assertEqual(len(self.store.history(PID)), 2)

    def test_html_escapes_preset_values(self):
        evil = str(uuid.uuid4())
        self.request("POST", "/api/v1/sync/push",
                     {"id": evil, "name": "<script>x</script>",
                      "content": {"name": "<script>x</script>", "type": "filament"}}, self.bearer())
        _, html = self.get("/")
        self.assertNotIn("<script>x</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.request("POST", "/api/v1/sync/push",
                     {"id": PID, "name": "My PLA", "content": {"name": "My PLA", "type": "filament",
                                                               "filament_notes": "<img src=x onerror=alert(1)>"},
                      "original_updated_time": str(self.v2["updated_time"])}, self.bearer())
        _, html = self.get(f"/preset?id={PID}")
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;img src=x", html)


if __name__ == "__main__":
    unittest.main()
