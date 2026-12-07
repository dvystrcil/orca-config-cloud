"""The index page splits presets into Filament | Process | Machine tabs."""

import unittest
import uuid

from tests.server_helpers import ServerCase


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

    def test_compare_lists_only_the_tabs_presets(self):
        # Comparing a filament with a printer makes no sense; the selects follow the tab.
        _, html = self.get("/?type=filament")
        self.assertIn(">My PETG</option>", html.replace("filament / ", ""))
        self.assertNotIn("My Printer</option>", html)


if __name__ == "__main__":
    unittest.main()
