"""Mapping a VS Code colour theme onto the web UI's CSS variables (ported from fc-viewer's
web/lib/theme.js, server side here so the page needs no theme logic of its own)."""

import json
import unittest
from pathlib import Path

from orca_config_cloud import themes

FIXTURE = Path(__file__).parent / "fixtures" / "themes" / "harbour-night.color-theme.jsonc"
THEME_GUIDE = Path(__file__).parent / "fixtures" / "theme-guide"

DARK_THEME = """{
  // Dark Modern, trimmed
  "name": "Test Dark",
  "type": "dark",
  "colors": {
    "editor.background": "#1f1f1f",
    "editor.foreground": "#cccccc",
    "descriptionForeground": "#9d9d9d",
    "textLink.foreground": "#4daafc",
    "panel.border": "#2b2b2b",
    "diffEditor.insertedTextBackground": "#9ccc2c33",
    "diffEditor.removedTextBackground": "#ff000033",
    "editorGutter.modifiedBackground": "#0078d4",
  },
}"""


class Jsonc(unittest.TestCase):
    def test_drops_comments_and_trailing_commas_but_not_inside_strings(self):
        src = """{
          // a line comment
          "name": "My // theme", /* block
          comment */ "url": "http://example.com/*x*/",
          "colors": { "editor.background": "#1e1e1e", },
          "tokenColors": [1, 2, ],
        }"""
        o = json.loads(themes.strip_jsonc(src))
        self.assertEqual(o["name"], "My // theme")
        self.assertEqual(o["url"], "http://example.com/*x*/")
        self.assertEqual(o["colors"]["editor.background"], "#1e1e1e")
        self.assertEqual(o["tokenColors"], [1, 2])

    def test_keeps_escaped_quotes_inside_strings(self):
        self.assertEqual(json.loads(themes.strip_jsonc('{"a": "x\\"// y", }')), {"a": 'x"// y'})


class Colours(unittest.TestCase):
    def test_reads_the_four_hex_forms_and_nothing_else(self):
        self.assertEqual(themes.parse_color("#fff"), (255, 255, 255, 1.0))
        self.assertEqual(themes.parse_color("#1e1e1e"), (30, 30, 30, 1.0))
        self.assertEqual(themes.parse_color("#ff000080"), (255, 0, 0, 128 / 255))
        self.assertEqual(themes.parse_color("#f008")[3], 0x88 / 255)
        for bad in ("red", None, 5, "#12345", "#1e1e1e;}body{color:red", "rgb(1,2,3)", "#1e1e1e\n"):
            self.assertIsNone(themes.parse_color(bad), bad)


class Mapping(unittest.TestCase):
    def test_built_in_themes_define_every_variable(self):
        for name in ("light", "dark"):
            for var in themes.THEME_VARS:
                self.assertTrue(themes.parse_color(themes.BUILTIN[name][var]), (name, var))

    def test_maps_the_vscode_keys_onto_the_variables(self):
        t = themes.vscode_to_theme(json.loads(themes.strip_jsonc(DARK_THEME)))
        self.assertEqual((t["name"], t["type"]), ("Test Dark", "dark"))
        v = t["vars"]
        self.assertEqual(v["--bg"], "#1f1f1f")
        self.assertEqual(v["--fg"], "#cccccc")
        self.assertEqual(v["--muted"], "#9d9d9d")
        self.assertEqual(v["--accent"], "#4daafc")
        self.assertEqual(v["--line"], "#2b2b2b")
        # translucent diff colours are flattened over the background
        self.assertEqual(v["--add"], "#384222")
        self.assertEqual(v["--del"], "#4c1919")
        # the gutter's "modified" colour, a quarter of the way from the background
        self.assertEqual(v["--chg"], "#17354c")
        self.assertEqual(set(v), {*themes.THEME_VARS, "--link"})

    def test_missing_keys_fall_back_to_the_built_in_of_the_same_type(self):
        light = themes.vscode_to_theme({"name": "Bare light", "type": "light", "colors": {"editor.background": "#fdf6e3"}})
        self.assertEqual(light["type"], "light")
        self.assertEqual(light["vars"]["--bg"], "#fdf6e3")
        self.assertEqual(light["vars"]["--accent"], themes.BUILTIN["light"]["--accent"])
        dark = themes.vscode_to_theme({"type": "dark", "colors": {}})
        self.assertEqual(dark["vars"], {**themes.BUILTIN["dark"], "--link": themes.BUILTIN["dark"]["--accent"]})
        self.assertEqual(dark["name"], "Imported theme")

    def test_theme_type_from_type_or_guessed_from_the_background(self):
        self.assertEqual(themes.vscode_to_theme({"type": "hc-black", "colors": {}})["type"], "dark")
        self.assertEqual(themes.vscode_to_theme({"type": "hc-light", "colors": {}})["type"], "light")
        self.assertEqual(themes.vscode_to_theme({"colors": {"editor.background": "#002b36"}})["type"], "dark")
        self.assertEqual(themes.vscode_to_theme({"colors": {"editor.background": "#fdf6e3"}})["type"], "light")

    def test_a_value_that_is_not_a_colour_is_ignored(self):
        t = themes.vscode_to_theme({"type": "dark", "colors": {
            "editor.background": "#000;}body{background:url(//evil)}", "editor.foreground": "expression(alert(1))"}})
        self.assertEqual(t["vars"]["--bg"], themes.BUILTIN["dark"]["--bg"])
        self.assertEqual(t["vars"]["--fg"], themes.BUILTIN["dark"]["--fg"])

    def test_accent_skips_candidates_too_close_to_the_background(self):
        # Dracula: no textLink.foreground, a grey button.background; focusBorder has 3.03:1
        t = themes.vscode_to_theme({"type": "dark", "colors": {
            "editor.background": "#282a36", "button.background": "#44475A",
            "editorLink.activeForeground": "#8BE9FD", "focusBorder": "#6272A4"}})
        self.assertEqual((t["vars"]["--accent"], t["vars"]["--link"]), ("#6272a4", "#6272a4"))
        dim = themes.vscode_to_theme({"type": "dark", "colors": {"editor.background": "#282a36", "button.background": "#2a2c38"}})
        self.assertEqual(dim["vars"]["--accent"], themes.BUILTIN["dark"]["--accent"])

    def test_the_fixture_file_maps_end_to_end(self):
        t = themes.vscode_to_theme(json.loads(themes.strip_jsonc(FIXTURE.read_text())))
        self.assertEqual((t["name"], t["type"]), ("Harbour Night", "dark"))
        self.assertEqual(t["vars"]["--bg"], "#14202e")
        self.assertEqual(t["vars"]["--fg"], "#d5dde6")
        self.assertEqual(t["vars"]["--muted"], "#93a4b5")
        self.assertEqual(t["vars"]["--line"], "#24384c")
        self.assertEqual(t["vars"]["--accent"], "#e0a43a")  # no textLink.foreground: the button colour


class ThemeGuideRoles(unittest.TestCase):
    """--accent and --link follow theme-guide's docs/roles.md; the values are those of its tests/test_roles.py"""

    def roles(self, name):
        v = themes.vscode_to_theme(json.loads(themes.strip_jsonc((THEME_GUIDE / name).read_text())))["vars"]
        return v["--accent"], v.get("--link")

    def test_the_button_is_the_accent_and_the_link_colour_the_link(self):
        self.assertEqual(self.roles("full-dark.jsonc"), ("#e0a040", "#60a0e0"))

    def test_without_candidates_both_are_the_built_in_accent(self):
        self.assertEqual(self.roles("sparse-light.json"), ("#0b6e4f", "#0b6e4f"))

    def test_an_accent_below_3_to_1_is_skipped(self):
        self.assertEqual(self.roles("low-contrast-accent.json"), ("#40c0a0", "#40c0a0"))  # focusBorder

    def test_values_that_are_not_colours_fall_back(self):
        self.assertEqual(self.roles("hostile.json"), ("#4fc39a", "#4fc39a"))

    def test_a_link_below_3_to_1_becomes_the_accent(self):
        v = themes.vscode_to_theme({"type": "dark", "colors": {
            "editor.background": "#202020", "button.background": "#e0a040", "textLink.foreground": "#252525"}})["vars"]
        self.assertEqual((v["--accent"], v["--link"]), ("#e0a040", "#e0a040"))


class SafeForPage(unittest.TestCase):
    def theme(self, **extra):
        return {"id": "t", "name": "T", "type": "dark", "vars": {**themes.BUILTIN["dark"], **extra}}

    def test_a_theme_without_a_link_colour_is_valid(self):
        old = self.theme()
        old["vars"].pop("--link", None)
        self.assertTrue(themes.safe_for_page(old))

    def test_a_link_that_is_not_a_plain_hex_colour_is_refused(self):
        self.assertTrue(themes.safe_for_page(self.theme(**{"--link": "#60a0e0"})))
        for bad in ("red;}body{display:none", "#60a0e0;x", "#60a0e0\n", "url(//evil.example/x)", "", None):
            self.assertFalse(themes.safe_for_page(self.theme(**{"--link": bad})), repr(bad))


if __name__ == "__main__":
    unittest.main()
