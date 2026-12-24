"""Themes for the web UI: built-in Light and Dark, and VS Code colour themes mapped onto the
same CSS variables.

Ported from fc-viewer (github.com/dvystrcil/fc-viewer, MIT, same author): web/lib/theme.js
does this mapping in the browser there. Here it runs on the server, so that only colours this
module has parsed and re-written as #rrggbb ever reach the page's CSS.

VS Code theme format: {name, type: "dark"|"light"|"hc-black"|"hc-light", colors: {"<key>": "#rrggbb[aa]"}}
https://code.visualstudio.com/api/references/theme-color
"""

from __future__ import annotations

import re

THEME_VARS = ("--bg", "--fg", "--muted", "--line", "--accent", "--add", "--del", "--chg")
# Set by an imported theme only. Without it the page's links use --accent. The built-ins must not
# define it: their :root rule also matches under an imported theme, so theirs would win there.
OPTIONAL_VARS = ("--link",)

BUILTIN = {
    "light": {"--bg": "#fbfaf7", "--fg": "#1d1d1b", "--muted": "#6b6a65", "--line": "#e4e1d8",
              "--accent": "#0b6e4f", "--add": "#e6f4ea", "--del": "#fce8e6", "--chg": "#fff4d6"},
    "dark": {"--bg": "#161614", "--fg": "#ecebe6", "--muted": "#9c9a92", "--line": "#33322e",
             "--accent": "#4fc39a", "--add": "#1d3326", "--del": "#3a2220", "--chg": "#3a3218"},
}

THEME_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,150}")  # an imported theme's id: its file name and CSS selector

_HEX = re.compile(r"#([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")


# ---- JSONC ------------------------------------------------------------------------------
def _string_end(s: str, i: int) -> int:
    """the index just past the JSON string that starts at s[i] == '"'"""
    j = i + 1
    while j < len(s) and s[j] != '"':
        j += 2 if s[j] == "\\" else 1
    return j + 1


def strip_jsonc(src: str) -> str:
    """drop // and /* */ comments and trailing commas outside strings"""
    out, i, n = [], 0, len(src)
    while i < n:
        if src[i] == '"':
            j = _string_end(src, i)
            out.append(src[i:j])
            i = j
        elif src.startswith("//", i):
            while i < n and src[i] != "\n":
                i += 1
        elif src.startswith("/*", i):
            e = src.find("*/", i + 2)
            i = n if e < 0 else e + 2
        else:
            out.append(src[i])
            i += 1
    s, res, k = "".join(out), [], 0
    while k < len(s):
        c = s[k]
        if c == '"':
            j = _string_end(s, k)
            res.append(s[k:j])
            k = j
            continue
        if c == ",":
            j = k + 1
            while j < len(s) and s[j].isspace():
                j += 1
            if j < len(s) and s[j] in "}]":
                k += 1
                continue
        res.append(c)
        k += 1
    return "".join(res)


# ---- colours ----------------------------------------------------------------------------
def parse_color(s):
    """(r, g, b, alpha 0..1) from #rgb, #rgba, #rrggbb or #rrggbbaa; None for anything else"""
    if not isinstance(s, str):
        return None
    m = _HEX.fullmatch(s.strip(" "))
    if not m:
        return None
    h = m.group(1)
    if len(h) <= 4:
        h = "".join(c + c for c in h)
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return r, g, b, (int(h[6:8], 16) / 255 if len(h) == 8 else 1.0)


def _hex(r, g, b) -> str:
    return "#" + "".join(f"{int(max(0, min(255, x)) + 0.5):02x}" for x in (r, g, b))


def over(fg, bg):
    """a (possibly translucent) colour flattened over an opaque background, as #rrggbb"""
    f, b = parse_color(fg), parse_color(bg)
    if not f:
        return None
    if not b or f[3] >= 1:
        return _hex(*f[:3])
    a = f[3]
    return _hex(*(f[i] * a + b[i] * (1 - a) for i in range(3)))


def mix(a, b, t):
    """t = 0 -> a, t = 1 -> b"""
    x, y = parse_color(a), parse_color(b)
    if not x or not y:
        return a
    return _hex(*(x[i] + (y[i] - x[i]) * t for i in range(3)))


def _rel_lum(c) -> float:
    return (0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]) / 255


def contrast(a, b) -> float:
    """WCAG contrast ratio of two opaque colours, 1..21"""
    def lum(c):
        lin = [(v / 255) / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in c[:3]]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    la, lb = sorted((lum(parse_color(a)), lum(parse_color(b))), reverse=True)
    return (la + 0.05) / (lb + 0.05)


MIN_CONTRAST = 3.0  # accent and link against the background


def theme_type(t: dict) -> str:
    ty = str(t.get("type") or "").lower()
    if ty in ("light", "hc-light"):
        return "light"
    if ty in ("dark", "hc-black", "hc"):
        return "dark"
    colors = t.get("colors") if isinstance(t.get("colors"), dict) else {}
    bg = parse_color(colors.get("editor.background"))
    return "light" if bg and _rel_lum(bg) > 0.5 else "dark"


def safe_for_page(t) -> bool:
    """an imported {id, name, type, vars} whose id, type and every var can go into CSS as is"""
    return (isinstance(t, dict) and isinstance(t.get("id"), str) and bool(THEME_ID.fullmatch(t["id"]))
            and t.get("type") in BUILTIN and isinstance(t.get("vars"), dict)
            and all(_HEX.fullmatch(str(t["vars"].get(k, ""))) for k in THEME_VARS)
            and all(_HEX.fullmatch(str(t["vars"][k])) for k in OPTIONAL_VARS if k in t["vars"]))


def vscode_to_theme(t: dict) -> dict:
    """VS Code theme object -> {name, type, vars}; every var is a #rrggbb this module wrote.
    --accent and --link follow theme-guide's rules (github.com/dvystrcil/theme-guide, docs/roles.md)."""
    ty = theme_type(t)
    base = BUILTIN[ty]
    c = t.get("colors") if isinstance(t.get("colors"), dict) else {}

    bg = over(c.get("editor.background"), base["--bg"]) or base["--bg"]

    def on(*keys):
        for k in keys:
            v = over(c.get(k), bg)
            if v:
                return v
        return None

    def tint(key):  # a gutter colour, a quarter of the way from the background
        v = on(key)
        return mix(bg, v, 0.25) if v else None

    def readable(*keys):  # the first candidate that stands out from the background
        for k in keys:
            v = on(k)
            if v and contrast(v, bg) >= MIN_CONTRAST:
                return v
        return None

    fg = on("editor.foreground", "foreground")
    ink = fg or base["--fg"]
    accent = readable("button.background", "focusBorder", "textLink.foreground") or base["--accent"]
    vars_ = {
        "--bg": bg,
        "--fg": ink,
        "--muted": on("descriptionForeground") or (mix(ink, bg, 0.3) if fg else base["--muted"]),
        "--line": on("panel.border") or (mix(ink, bg, 0.8) if fg else base["--line"]),
        "--accent": accent,
        "--link": readable("textLink.foreground") or accent,
        "--add": on("diffEditor.insertedTextBackground") or tint("editorGutter.addedBackground") or base["--add"],
        "--del": on("diffEditor.removedTextBackground") or tint("editorGutter.deletedBackground") or base["--del"],
        "--chg": tint("editorGutter.modifiedBackground") or base["--chg"],
    }
    return {"name": str(t.get("name") or "Imported theme")[:200], "type": ty, "vars": vars_}
