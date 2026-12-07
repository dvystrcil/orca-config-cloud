"""Importing a VS Code colour theme from an extension (.vsix), with the network mocked.

Ported from fc-viewer's test/test_themeimport.py; the server side is in test_web_themes.py."""
import gzip
import io
import json
import unittest
import zipfile

from orca_config_cloud import themeimport as ti


def make_vsix(themes, files, extra=None):
    """themes: contributes.themes entries; files: {path inside extension/: bytes|str}"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("extension.vsixmanifest", "<PackageManifest/>")
        z.writestr("extension/package.json", json.dumps({"name": "fixture-themes", "publisher": "acme",
                                                         "contributes": {"themes": themes}}))
        for p, data in files.items():
            z.writestr("extension/" + p, data)
        for p, data in (extra or {}).items():
            z.writestr(p, data)
    return buf.getvalue()


BASE = """// the shared base, JSONC
{ "colors": { "editor.background": "#101010", "editor.foreground": "#eeeeee", "button.background": "#123456", }, }"""
MID = json.dumps({"include": "../base/base.json", "colors": {"editor.background": "#202020"}})
DARK = json.dumps({"name": "Fixture Dark", "include": "./mid.json", "colors": {"focusBorder": "#ff00ff"}})
LIGHT = json.dumps({"name": "Fixture Light", "colors": {"editor.background": "#fafafa"}})
FIXTURE = make_vsix(
    [{"label": "Fixture Dark (by Acme)", "uiTheme": "vs-dark", "path": "./themes/dark.json"},
     {"label": "Fixture Light (by Acme)", "uiTheme": "vs", "path": "./themes/light.json"},
     {"label": "Escape", "uiTheme": "vs-dark", "path": "../../../etc/passwd"},
     {"label": "High Contrast", "uiTheme": "hc-black", "path": "themes/hc.json"},
     {"label": "Loops", "uiTheme": "vs-dark", "path": "themes/loop-a.json"}],
    {"themes/dark.json": DARK, "themes/mid.json": MID, "base/base.json": BASE, "themes/light.json": LIGHT,
     "themes/hc.json": json.dumps({"colors": {"editor.background": "#000000"}}),
     "themes/loop-a.json": json.dumps({"include": "./loop-b.json", "colors": {}}),
     "themes/loop-b.json": json.dumps({"include": "./loop-a.json", "colors": {}})},
    extra={"etc/passwd": "root:x:0:0"})


class FakeResp:
    def __init__(self, status, body=b"", headers=None):
        self.status, self._body, self._headers = status, io.BytesIO(body), {k.lower(): v for k, v in (headers or {}).items()}

    def getheader(self, name, default=None):
        return self._headers.get(name.lower(), default)

    def read(self, n=-1):
        return self._body.read(n)

    def close(self):
        pass


class FakeNet:
    """routes[(host, path)] -> FakeResp; records every request"""
    def __init__(self, routes):
        self.routes, self.seen = routes, []

    def connect(self, host):
        net = self

        class Conn:
            def request(self, method, path, headers=None):
                net.seen.append((host, path))
                self.resp = net.routes.get((host, path)) or FakeResp(404, b"{}")

            def getresponse(self):
                return self.resp

            def close(self):
                pass
        return Conn()


OVSX_META = ("open-vsx.org", "/api/acme/fixture-themes/latest")
OVSX_FILE = ("open-vsx.org", "/api/acme/fixture-themes/1.0.0/file/acme.fixture-themes-1.0.0.vsix")
CDN_FILE = ("openvsx.eclipsecontent.org", "/acme/fixture-themes/1.0.0/acme.fixture-themes-1.0.0.vsix")
MKT = ("marketplace.visualstudio.com", "/_apis/public/gallery/publishers/acme/vsextensions/fixture-themes/latest/vspackage")


def ovsx_routes(vsix=FIXTURE, cdn_host="openvsx.eclipsecontent.org"):
    meta = json.dumps({"files": {"download": "https://open-vsx.org" + OVSX_FILE[1]}}).encode()
    return {OVSX_META: FakeResp(200, meta, {"Content-Type": "application/json"}),
            OVSX_FILE: FakeResp(302, b"", {"Location": f"https://{cdn_host}{CDN_FILE[1]}"}),
            (cdn_host, CDN_FILE[1]): FakeResp(200, vsix)}


class Refs(unittest.TestCase):
    def test_accepts_the_four_forms(self):
        self.assertEqual(ti.parse_ref("https://vscodethemes.com/e/SamsadChalilValappil.liquid-glass-theme/liquid-glass-dark-by-samsad"),
                         ("SamsadChalilValappil", "liquid-glass-theme", "liquid-glass-dark-by-samsad"))
        self.assertEqual(ti.parse_ref("https://marketplace.visualstudio.com/items?itemName=dracula-theme.theme-dracula"),
                         ("dracula-theme", "theme-dracula", None))
        self.assertEqual(ti.parse_ref("https://open-vsx.org/extension/dracula-theme/theme-dracula"),
                         ("dracula-theme", "theme-dracula", None))
        self.assertEqual(ti.parse_ref("  dracula-theme.theme-dracula "), ("dracula-theme", "theme-dracula", None))
        self.assertEqual(ti.parse_ref("https://vscodethemes.com/e/a.b"), ("a", "b", None))

    def test_rejects_anything_else(self):
        for bad in ("https://evil.example/e/a.b/c", "http://vscodethemes.com/e/a.b/c", "a", "a.b/../c", "../x.y",
                    "https://open-vsx.org/extension/a", "file:///etc/passwd", "a.b c", ""):
            with self.assertRaises(ti.ThemeImportError, msg=bad):
                ti.parse_ref(bad)

    def test_slugify_matches_vscodethemes(self):
        self.assertEqual(ti.slugify("Liquid Glass Dark (by Samsad)"), "liquid-glass-dark-by-samsad")
        self.assertEqual(ti.slugify("Dracula Soft"), "dracula-soft")


class Fetching(unittest.TestCase):
    def test_open_vsx_first_following_its_cdn_redirect(self):
        net = FakeNet(ovsx_routes())
        data, url = ti.download_vsix("acme", "fixture-themes", connect=net.connect)
        self.assertEqual(data, FIXTURE)
        self.assertEqual(url, "https://openvsx.eclipsecontent.org" + CDN_FILE[1])
        self.assertNotIn(MKT, net.seen)

    def test_falls_back_to_the_marketplace_gzip(self):
        net = FakeNet({MKT: FakeResp(200, gzip.compress(FIXTURE), {"Content-Encoding": "gzip"})})
        data, url = ti.download_vsix("acme", "fixture-themes", connect=net.connect)
        self.assertEqual(data, FIXTURE)
        self.assertTrue(url.startswith("https://marketplace.visualstudio.com/"))
        self.assertIn(OVSX_META, net.seen)

    def test_refuses_a_redirect_to_another_host_or_to_http(self):
        net = FakeNet(ovsx_routes(cdn_host="evil.example"))
        with self.assertRaisesRegex(ti.ThemeImportError, "evil.example"):
            ti.fetch("https://open-vsx.org" + OVSX_FILE[1], ti.MAX_DOWNLOAD, connect=net.connect)
        self.assertNotIn(("evil.example", CDN_FILE[1]), net.seen)
        net = FakeNet({OVSX_FILE: FakeResp(302, b"", {"Location": "http://openvsx.eclipsecontent.org/x.vsix"})})
        with self.assertRaisesRegex(ti.ThemeImportError, "https"):
            ti.fetch("https://open-vsx.org" + OVSX_FILE[1], ti.MAX_DOWNLOAD, connect=net.connect)
        with self.assertRaises(ti.ThemeImportError):
            ti.fetch("https://evil.example/x", 100, connect=net.connect)

    def test_download_cap_is_enforced_while_reading_and_after_gunzip(self):
        big = b"x" * 5000
        net = FakeNet({("open-vsx.org", "/big"): FakeResp(200, big)})
        with self.assertRaisesRegex(ti.ThemeImportError, "too large"):
            ti.fetch("https://open-vsx.org/big", 4096, connect=net.connect)
        bomb = gzip.compress(b"\0" * 100_000)  # ~100 bytes on the wire
        net = FakeNet({("open-vsx.org", "/bomb"): FakeResp(200, bomb, {"Content-Encoding": "gzip"})})
        with self.assertRaisesRegex(ti.ThemeImportError, "too large"):
            ti.fetch("https://open-vsx.org/bomb", 4096, connect=net.connect)

    def test_too_many_redirects(self):
        routes = {("open-vsx.org", f"/r{i}"): FakeResp(302, b"", {"Location": f"/r{i + 1}"}) for i in range(10)}
        with self.assertRaisesRegex(ti.ThemeImportError, "redirect"):
            ti.fetch("https://open-vsx.org/r0", 100, connect=FakeNet(routes).connect)


class Vsix(unittest.TestCase):
    def test_lists_the_themes(self):
        themes = ti.list_themes(FIXTURE)
        self.assertEqual([(t["label"], t["uiTheme"]) for t in themes][:2],
                         [("Fixture Dark (by Acme)", "vs-dark"), ("Fixture Light (by Acme)", "vs")])

    def test_follows_the_include_chain_and_maps_type(self):
        t = ti.load_theme(FIXTURE, 0)
        self.assertEqual(t["name"], "Fixture Dark")
        self.assertEqual(t["type"], "dark")
        # base < mid < dark: the including file wins
        self.assertEqual(t["colors"], {"editor.background": "#202020", "editor.foreground": "#eeeeee",
                                       "button.background": "#123456", "focusBorder": "#ff00ff"})
        light = ti.load_theme(FIXTURE, 1)
        self.assertEqual((light["name"], light["type"]), ("Fixture Light", "light"))
        hc = ti.load_theme(FIXTURE, 3)
        self.assertEqual((hc["name"], hc["type"]), ("High Contrast", "dark"))  # label as the name, hc-black -> dark

    def test_only_colour_values_are_kept(self):
        vsix = make_vsix([{"label": "x", "uiTheme": "vs-dark", "path": "t.json"}],
                         {"t.json": json.dumps({"colors": {"editor.background": "#101010",
                                                           "editor.foreground": "#fff;}body{display:none",
                                                           "focusBorder": "url(//evil.example)", "a.b": 5}})})
        self.assertEqual(ti.load_theme(vsix, 0)["colors"], {"editor.background": "#101010"})

    def test_path_traversal_is_refused(self):
        with self.assertRaisesRegex(ti.ThemeImportError, "outside"):
            ti.load_theme(FIXTURE, 2)
        bad_include = make_vsix([{"label": "x", "uiTheme": "vs", "path": "t.json"}],
                                {"t.json": json.dumps({"include": "../../extension.vsixmanifest", "colors": {}})})
        with self.assertRaisesRegex(ti.ThemeImportError, "outside"):
            ti.load_theme(bad_include, 0)

    def test_include_cycles_are_refused(self):
        with self.assertRaisesRegex(ti.ThemeImportError, "include"):
            ti.load_theme(FIXTURE, 4)

    def test_an_oversize_member_is_refused_even_if_its_header_lies(self):
        huge = make_vsix([{"label": "big", "uiTheme": "vs-dark", "path": "big.json"}],
                         {"big.json": '{"colors": {}, "pad": "' + "a" * (ti.MAX_MEMBER + 10) + '"}'})
        with self.assertRaisesRegex(ti.ThemeImportError, "too large"):
            ti.load_theme(huge, 0)
        # forge the declared size in both headers: the real read is still capped
        small = make_vsix([{"label": "x", "uiTheme": "vs", "path": "x.json"}], {"x.json": '{"colors": {}}' + " " * (ti.MAX_MEMBER + 100)})
        forged = bytearray(small)
        for sig in (b"PK\x03\x04", b"PK\x01\x02"):
            i = 0
            while (i := forged.find(sig, i)) >= 0:
                off = 22 if sig == b"PK\x03\x04" else 24
                namelen_off = 26 if sig == b"PK\x03\x04" else 28
                n = int.from_bytes(forged[i + namelen_off:i + namelen_off + 2], "little")
                name_off = i + (30 if sig == b"PK\x03\x04" else 46)
                if forged[name_off:name_off + n] == b"extension/x.json":
                    forged[i + off:i + off + 4] = (10).to_bytes(4, "little")
                i += 4
        with self.assertRaises(ti.ThemeImportError):
            ti.load_theme(bytes(forged), 0)

    def test_not_a_zip_or_no_themes(self):
        with self.assertRaisesRegex(ti.ThemeImportError, "vsix"):
            ti.list_themes(b"not a zip")
        with self.assertRaisesRegex(ti.ThemeImportError, "no colour themes"):
            ti.list_themes(make_vsix([], {}))

    def test_preselect_by_slug(self):
        themes = ti.list_themes(FIXTURE)
        self.assertEqual(ti.preselect(themes, "fixture-light-by-acme"), (1, "label"))
        self.assertEqual(ti.preselect(themes, "high-contrast"), (3, "label"))
        self.assertEqual(ti.preselect(themes, "fixture-light"), (1, "label prefix"))
        self.assertEqual(ti.preselect(themes, "nothing-like-it"), (None, None))
        self.assertEqual(ti.preselect(themes, None), (None, None))
        self.assertEqual(ti.preselect(themes[:1], None), (0, "only theme"))


class Deadline(unittest.TestCase):
    def test_a_slow_download_is_cut_off_by_the_overall_deadline(self):
        """the socket timeout bounds each read; a server that trickles bytes is stopped by the total"""
        now = [0.0]

        class Slow(FakeResp):
            def read(self, n=-1):
                now[0] += 10  # every chunk takes 10 s
                return b"x"

        net = FakeNet({("open-vsx.org", "/slow"): Slow(200)})
        with self.assertRaisesRegex(ti.ThemeImportError, "took too long"):
            ti.fetch("https://open-vsx.org/slow", 4096, connect=net.connect, clock=lambda: now[0])
        self.assertLessEqual(now[0], ti.DEADLINE + 10)


if __name__ == "__main__":
    unittest.main()
