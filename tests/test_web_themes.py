"""Themes in the web UI: built-in Auto/Light/Dark, VS Code themes imported by registry id into
the state dir (never the git store), and the pick kept in the browser (localStorage)."""

import json
import re
import unittest
from urllib.parse import urlencode

from orca_config_cloud import themeimport
from tests.server_helpers import ServerCase
from tests.test_themeimport import FakeNet, ovsx_routes

FORM = {"Content-Type": "application/x-www-form-urlencoded"}
CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
       "connect-src 'self'; form-action 'self'")


class WebThemesTest(ServerCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.net = FakeNet(ovsx_routes())
        self.httpd.themes.connect = self.net.connect

    def get(self, path, auth=True):
        return self.request("GET", path, headers=self.basic() if auth else {}, raw=True)

    def post(self, path, form, origin=None):
        hdrs = {**self.basic(), **FORM}
        if origin:
            hdrs["Origin"] = origin
        return self.request("POST", path, urlencode(form), hdrs, raw=True)

    def post_no_redirect(self, path, form):
        """(status, Location) without following a 303"""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        conn.request("POST", path, urlencode(form), {**self.basic(), **FORM})
        r = conn.getresponse()
        r.read()
        conn.close()
        return r.status, r.getheader("Location")

    def import_dark(self):
        st, loc = self.post_no_redirect("/themes/import", {"ref": "acme.fixture-themes", "theme": "0"})
        self.assertEqual(st, 303)
        return loc

    # -- built-ins and the picker ---------------------------------------------------------
    def test_every_page_offers_auto_light_dark_and_a_way_to_import(self):
        for path in ("/", "/?type=process", "/themes"):
            st, html = self.get(path)
            self.assertEqual(st, 200, path)
            self.assertIn('<select id="theme-sel"', html)
            for value, label in (("auto", "Auto"), ("light", "Light"), ("dark", "Dark")):
                self.assertRegex(html, rf'<option value="{value}">{label}')
            self.assertIn('<option value="manage">', html)
            self.assertIn('id="theme-toggle"', html)
            # the pick is kept in the browser, read before the page paints
            self.assertIn("localStorage", html)
            self.assertLess(html.index("orca-config-cloud.theme"), html.index("<body>"))

    def test_dark_applies_for_the_dark_pick_and_for_auto_on_a_dark_system(self):
        _, html = self.get("/")
        self.assertIn(':root[data-theme="dark"]{--bg:#161614;', html)
        self.assertRegex(html, r'@media \(prefers-color-scheme:dark\)\{:root:not\(\[data-theme\]\),'
                               r':root\[data-theme="auto"\]\{--bg:#161614;')

    def test_the_content_security_policy_is_unchanged(self):
        import urllib.request
        req = urllib.request.Request(self.base + "/themes", headers=self.basic())
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.headers["Content-Security-Policy"], CSP)

    def test_the_themes_page_needs_sign_in(self):
        self.assertEqual(self.get("/themes", auth=False)[0], 401)
        self.assertEqual(self.request("POST", "/themes/import", "ref=a.b", FORM, raw=True)[0], 401)

    # -- importing --------------------------------------------------------------------------
    def test_an_extension_with_several_themes_asks_which_one(self):
        st, html = self.post("/themes/import", {"ref": "https://vscodethemes.com/e/acme.fixture-themes/fixture-light-by-acme"})
        self.assertEqual(st, 200)
        self.assertIn("acme.fixture-themes has 5 themes", html)
        self.assertIn('value="0"> Fixture Dark (by Acme)', html)
        self.assertIn('value="1" checked> Fixture Light (by Acme)', html)  # matched the URL's slug
        self.assertIn('name="ref" value="https://vscodethemes.com/e/acme.fixture-themes/fixture-light-by-acme"', html)

    def test_importing_stores_it_in_the_state_dir_and_offers_it_everywhere(self):
        head = self.store.head()
        loc = self.import_dark()
        self.assertEqual(loc, "/themes?use=acme-fixture-themes-fixture-dark-by-acme")
        files = sorted(p.name for p in self.themes_dir.iterdir())
        self.assertEqual(files, ["acme-fixture-themes-fixture-dark-by-acme.json"])
        rec = json.loads((self.themes_dir / files[0]).read_text())
        self.assertEqual((rec["name"], rec["type"], rec["source"]["extension"]), ("Fixture Dark", "dark", "acme.fixture-themes"))
        self.assertEqual(self.store.head(), head)  # nothing went into the git store
        for path in ("/", "/themes"):
            _, html = self.get(path)
            self.assertIn('<optgroup label="Imported"><option value="srv:acme-fixture-themes-fixture-dark-by-acme">'
                          'Fixture Dark (dark)</option></optgroup>', html)
            self.assertIn(':root[data-theme="srv:acme-fixture-themes-fixture-dark-by-acme"]{--bg:#202020;--fg:#eeeeee;', html)
        _, html = self.get(loc)
        self.assertIn("acme.fixture-themes", html)

    def test_the_vsix_is_downloaded_once_for_choose_then_import(self):
        self.post("/themes/import", {"ref": "acme.fixture-themes"})
        seen = len(self.net.seen)
        self.import_dark()
        self.assertEqual(len(self.net.seen), seen)

    def test_import_errors_are_shown_and_store_nothing(self):
        for form in ({"ref": "https://evil.example/e/a.b"}, {"ref": "acme.fixture-themes", "theme": "2"},
                     {"ref": "acme.fixture-themes", "theme": "99"}, {"ref": "acme.fixture-themes", "theme": "x"}, {}):
            st, html = self.post("/themes/import", form)
            self.assertEqual(st, 400, form)
            self.assertIn('class="error"', html)
        self.assertEqual(list(self.themes_dir.iterdir()) if self.themes_dir.exists() else [], [])

    def test_cross_site_posts_are_refused(self):
        st, _ = self.post("/themes/import", {"ref": "acme.fixture-themes", "theme": "0"}, origin="https://evil.example")
        self.assertEqual(st, 403)
        self.import_dark()
        st, _ = self.post("/themes/delete", {"id": "acme-fixture-themes-fixture-dark-by-acme"}, origin="https://evil.example")
        self.assertEqual(st, 403)
        self.assertEqual(len(list(self.themes_dir.iterdir())), 1)

    def test_the_number_of_themes_is_capped(self):
        self.themes_dir.mkdir(parents=True, exist_ok=True)
        for i in range(themeimport.ThemeStore.MAX_THEMES):
            (self.themes_dir / f"t{i}.json").write_text(json.dumps({"id": f"t{i}", "name": "x", "type": "dark", "colors": {}}))
        st, html = self.post("/themes/import", {"ref": "acme.fixture-themes", "theme": "0"})
        self.assertEqual(st, 400)
        self.assertIn("delete one first", html)

    def test_at_the_cap_nothing_is_downloaded(self):
        self.themes_dir.mkdir(parents=True, exist_ok=True)
        for i in range(themeimport.ThemeStore.MAX_THEMES):
            (self.themes_dir / f"t{i}.json").write_text(json.dumps({"id": f"t{i}", "name": "x", "type": "dark", "colors": {}}))
        st, _ = self.post("/themes/import", {"ref": "acme.fixture-themes"})
        self.assertEqual(st, 400)
        self.assertEqual(self.net.seen, [])

    def test_a_theme_stored_earlier_is_mapped_by_the_current_rules(self):
        # the file keeps the VS Code colours, not the page's variables, so no re-import is needed
        self.themes_dir.mkdir(parents=True, exist_ok=True)
        (self.themes_dir / "old.json").write_text(json.dumps({"id": "old", "name": "Old", "type": "dark", "colors": {
            "editor.background": "#202020", "button.background": "#e0a040", "textLink.foreground": "#60a0e0"}}))
        _, html = self.get("/")
        rule = re.search(r':root\[data-theme="srv:old"\]\{([^}]*)\}', html).group(1)
        self.assertIn("--accent:#e0a040;", rule)
        self.assertIn("--link:#60a0e0;", rule)

    # -- deleting ---------------------------------------------------------------------------
    def test_delete_removes_it_from_disk_and_the_picker(self):
        self.import_dark()
        st, loc = self.post_no_redirect("/themes/delete", {"id": "acme-fixture-themes-fixture-dark-by-acme"})
        self.assertEqual((st, loc), (303, "/themes"))
        self.assertEqual(list(self.themes_dir.iterdir()), [])
        _, html = self.get("/")
        self.assertNotIn("srv:acme", html)
        st, _ = self.post("/themes/delete", {"id": "../store.git"})
        self.assertEqual(st, 404)

    # -- untrusted content ------------------------------------------------------------------
    def test_a_tampered_theme_file_cannot_inject_css_or_html(self):
        self.themes_dir.mkdir(parents=True, exist_ok=True)
        (self.themes_dir / "evil.json").write_text(json.dumps({
            "id": "evil", "name": "</style><script>alert(1)</script>", "type": "dark\"]{}*{",
            "colors": {"editor.background": "#000}body{display:none", "editor.foreground": "#abc",
                       "textLink.foreground": "url(//evil.example/x)"}}))
        (self.themes_dir / "bad id.json").write_text(json.dumps({"id": "bad id", "name": "x", "type": "dark", "colors": {}}))
        _, html = self.get("/")
        self.assertNotIn("<script>alert(1)", html)
        self.assertIn("&lt;/style&gt;&lt;script&gt;alert(1)&lt;/script&gt; (dark)", html)
        style = html[html.index("<style>"):html.index("</style>")]
        rule = re.search(r':root\[data-theme="srv:evil"\]\{([^}]*)\}', style).group(1)
        self.assertNotIn("display:none", style)
        self.assertNotIn("url(", style)
        self.assertIn("--fg:#aabbcc", rule)
        self.assertIn("--bg:#161614", rule)  # not a colour: the built-in dark value
        self.assertNotIn("bad id", html)


class PageScriptTest(unittest.TestCase):
    def test_theme_ids_cannot_close_the_script_element(self):
        from orca_config_cloud import themes, web
        html = web.page("x", "", [{"id": "</script><b>", "name": "n", "type": "dark", "vars": themes.BUILTIN["dark"]}]).decode()
        self.assertNotIn("</script><b>", html)


class LinkColourTest(unittest.TestCase):
    """links take --link; a theme without one, and the built-ins, keep links in --accent"""

    def css(self, **link):
        from orca_config_cloud import themes, web
        old = {k: v for k, v in themes.BUILTIN["dark"].items() if k != "--link"}
        html = web.page("x", "", [{"id": "t", "name": "T", "type": "dark", "vars": {**old, **link}}]).decode()
        return html[html.index("<style>"):html.index("</style>")]

    def test_links_use_the_link_colour_and_fall_back_to_the_accent(self):
        css = self.css(**{"--link": "#60a0e0"})
        self.assertIn("}a{color:var(--link,var(--accent))}", css)
        self.assertIn("outline:2px solid var(--accent)", css)
        self.assertRegex(css, r':root\[data-theme="srv:t"\]\{[^}]*--link:#60a0e0;')

    def test_no_link_colour_leaks_into_a_theme_that_has_none(self):
        # a --link on plain :root (the built-in Light) would win over the fallback in every such theme
        css = self.css()
        self.assertIn(':root[data-theme="srv:t"]{', css)
        self.assertNotIn("--link:", css)

    def test_an_unsafe_link_colour_never_reaches_the_page(self):
        css = self.css(**{"--link": "red;}body{display:none"})
        self.assertNotIn("display:none", css)
        self.assertNotIn("srv:t", css)


class NoStateDirTest(unittest.TestCase):
    def test_without_a_themes_dir_import_is_refused_but_pages_render(self):
        from orca_config_cloud.themeimport import ThemeImportError, ThemeStore
        store = ThemeStore(None)
        self.assertEqual(store.for_page(), [])
        with self.assertRaises(ThemeImportError):
            store.import_("acme.fixture-themes", 0)
        self.assertFalse(store.delete("x"))


if __name__ == "__main__":
    unittest.main()
