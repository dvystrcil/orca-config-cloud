"""The index page splits presets into Filament | Process | Machine tabs."""

import unittest
import uuid
from pathlib import Path

from tests.server_helpers import ServerCase

FIXTURE_PROFILES = Path(__file__).parent / "fixtures" / "ondisk" / "profiles"


class IndexTabsTest(ServerCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.session = self.login_session()
        presets = [("My PLA", "filament", "Generic PLA @System"), ("My PETG", "filament", "Generic PETG @System"),
                   ("Fine", "print", "0.20mm Standard @Test"), ("My Printer", "printer", "Test Printer")]
        for name, ptype, parent in presets:
            st, _ = self.request("POST", "/api/v1/sync/push",
                                 {"id": str(uuid.uuid4()), "name": name,
                                  "content": {"name": name, "type": ptype, "inherits": parent}}, self.bearer())
            self.assertEqual(st, 200)

    def get(self, path):
        return self.request("GET", path, headers=self.basic(), raw=True)

    def test_three_tabs_with_counts(self):
        st, html = self.get("/")
        self.assertEqual(st, 200)
        self.assertIn('<nav class="tabs" role="tablist">', html)
        for ptype, label in (("filament", "Filament (2)"), ("process", "Process (1)"), ("machine", "Machine (1)")):
            self.assertIn(f'href="/?type={ptype}"', html)
            self.assertIn(label, html)

    def test_filament_is_the_default_tab(self):
        _, html = self.get("/")
        self.assertIn('href="/?type=filament" aria-selected="true"', html)
        self.assertIn("My PLA", html)
        self.assertNotIn(">Fine<", html)
        self.assertNotIn(">My Printer<", html)

    def test_process_tab_shows_only_process_presets(self):
        _, html = self.get("/?type=process")
        self.assertIn('href="/?type=process" aria-selected="true"', html)
        self.assertIn(">Fine<", html)
        self.assertNotIn(">My PLA<", html)
        self.assertNotIn(">My Printer<", html)

    def test_machine_tab_shows_only_machine_presets(self):
        _, html = self.get("/?type=machine")
        self.assertIn(">My Printer<", html)
        self.assertNotIn(">My PLA<", html)

    def test_unknown_type_falls_back_to_filament(self):
        _, html = self.get("/?type=nope")
        self.assertIn('href="/?type=filament" aria-selected="true"', html)

    def test_compare_still_lists_every_preset(self):
        # The owner keeps Compare as it was: every preset, on every tab.
        _, html = self.get("/?type=process")
        self.assertIn("filament / My PLA</option>", html)
        self.assertIn("machine / My Printer</option>", html)



class FilamentTypeTabsTest(ServerCase, unittest.TestCase):
    """On the Filament tab, one sub-tab per filament_type, resolved through the parent chain."""
    profiles_dir = FIXTURE_PROFILES

    def setUp(self):
        super().setUp()
        self.session = self.login_session()
        presets = [
            ("Plain PLA", {"inherits": "Generic PLA @System"}),                      # PLA from the system parent
            ("Own PETG", {"inherits": "Generic PLA @System", "filament_type": "PETG"}),  # its own value wins
            ("My ASA-CF", {"inherits": "Generic PLA @System", "filament_type": "ASA-CF"}),
            ("Child of ASA-CF", {"inherits": "My ASA-CF"}),                          # parent is a user preset
            ("Orphan", {"inherits": "No Such Parent"}),                              # unresolvable
        ]
        for name, extra in presets:
            st, _ = self.request("POST", "/api/v1/sync/push",
                                 {"id": str(uuid.uuid4()), "name": name,
                                  "content": {"name": name, "type": "filament"} | extra}, self.bearer())
            self.assertEqual(st, 200)

    def get(self, path):
        return self.request("GET", path, headers=self.basic(), raw=True)

    def test_sub_tabs_by_type_with_counts_all_first_other_last(self):
        _, html = self.get("/?type=filament")
        labels = ["All (5)", "ASA-CF (2)", "PETG (1)", "PLA (1)", "Other (1)"]
        positions = [html.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('href="/?type=filament&amp;ftype=ASA-CF"', html)

    def test_all_is_the_default_sub_tab(self):
        _, html = self.get("/?type=filament")
        self.assertIn('href="/?type=filament" aria-selected="true">All (5)', html)
        for name in ("Plain PLA", "Own PETG", "My ASA-CF", "Child of ASA-CF", "Orphan"):
            self.assertIn(f">{name}</a>", html)

    def test_a_sub_tab_shows_only_that_type(self):
        _, html = self.get("/?type=filament&ftype=ASA-CF")
        self.assertIn('href="/?type=filament&amp;ftype=ASA-CF" aria-selected="true"', html)
        self.assertIn(">My ASA-CF</a>", html)
        self.assertIn(">Child of ASA-CF</a>", html)
        self.assertNotIn(">Plain PLA</a>", html)
        self.assertNotIn(">Own PETG</a>", html)

    def test_other_holds_unresolvable_presets(self):
        _, html = self.get("/?type=filament&ftype=Other")
        self.assertIn(">Orphan</a>", html)
        self.assertNotIn(">Plain PLA</a>", html)

    def test_unknown_sub_tab_falls_back_to_all(self):
        _, html = self.get("/?type=filament&ftype=Nope")
        self.assertIn('href="/?type=filament" aria-selected="true">All (5)', html)

    def test_process_tab_has_no_filament_sub_tabs(self):
        _, html = self.get("/?type=process")
        self.assertNotIn("ftype=", html)


if __name__ == "__main__":
    unittest.main()
