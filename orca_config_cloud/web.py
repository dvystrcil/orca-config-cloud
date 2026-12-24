"""Server-rendered HTML for the preset browser: no JavaScript framework, no external assets."""

from __future__ import annotations

import datetime as dt
import json
from html import escape
from urllib.parse import quote, urlencode

from . import themes
from .cloudstore import TYPE_FOLDERS
from .overrides import _split_serialized, compute_overrides

CSS = """
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px}footer{margin-top:32px;font-size:13px}a{color:var(--link,var(--accent))}h1{font-size:22px;margin:0 0 4px}
h2{font-size:16px;margin:28px 0 8px;text-transform:capitalize}.muted{color:var(--muted)}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:600;color:var(--muted);font-size:13px}td code,pre{font:13px ui-monospace,monospace;white-space:pre-wrap;word-break:break-all;margin:0}
tr.changed td,tr.override.changed td{background:var(--chg)}tr.added td{background:var(--add)}tr.removed td{background:var(--del)}
tr.same td{color:var(--muted)}nav{margin-bottom:16px}button{font:inherit;padding:4px 10px;cursor:pointer}
ol.history{list-style:none;padding:0}li.version{display:flex;gap:12px;align-items:center;padding:6px 0;border-bottom:1px solid var(--line)}
li.version form{margin:0 0 0 auto}
nav.tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);margin:20px 0 16px}
nav.tabs a{padding:8px 14px;text-decoration:none;color:var(--muted);border:1px solid transparent;border-bottom:0;border-radius:6px 6px 0 0;margin-bottom:-1px}
nav.tabs a[aria-selected="true"]{color:var(--fg);border-color:var(--line);background:var(--bg);font-weight:600}.pill{font-size:12px;padding:1px 6px;border-radius:8px;border:1px solid var(--line)}
nav.top{display:flex;align-items:center;gap:8px}.theme-ctl{margin-left:auto;display:flex;gap:4px;align-items:center}
.error{border:1px solid var(--line);background:var(--del);padding:8px 12px;border-radius:6px}
.theme-pick{display:block;padding:2px 0}input.ref{width:min(100%,640px);font:inherit;padding:4px 6px}
.gh{display:flex;color:var(--muted);flex:none}.gh:hover,.gh:focus-visible{color:var(--fg)}
.gh:focus-visible{outline:2px solid var(--accent);outline-offset:2px}.gh svg{fill:currentColor;display:block}
.gh .octo-arm{transform-origin:130px 106px}.gh:hover .octo-arm,.gh:focus-visible .octo-arm{animation:octocat-wave 560ms ease-in-out}
@keyframes octocat-wave{0%,100%{transform:rotate(0deg)}20%,60%{transform:rotate(-25deg)}40%,80%{transform:rotate(10deg)}}
@media (prefers-reduced-motion:reduce){.gh .octo-arm{animation:none!important}}
"""

# The link to this repo, as fc-viewer's top bar has it; it takes the theme's text colours.
REPO_LINK = """<a class="gh" href="https://github.com/dvystrcil/orca-config-cloud" target="_blank" rel="noopener noreferrer"
   title="orca-config-cloud on GitHub" aria-label="orca-config-cloud source on GitHub">
  <!-- the octocat from github-corners (MIT, Tim Holman), turned upright; its arm waves on hover -->
  <svg viewBox="106 31 120 120" width="24" height="24" aria-hidden="true"><g transform="rotate(-45 166 91)">
    <path class="octo-arm" d="M128 109c-15-9-9-19-9-19 3-7 2-11 2-11-1-7 3-2 3-2 4 5 2 11 2 11-3 10 5 15 9 16"/>
    <path class="octo-body" d="M115 115s4 2 5 0l14-14c3-2 6-3 8-3-8-11-15-24 2-41 5-5 10-7 16-7 1-2 3-7 12-11 0 0 5 3 7 16 4 2 8 5 12 9s7 8 9 12c14 3 17 7 17 7-4 8-9 11-11 11 0 6-2 11-7 16-16 16-30 10-41 2 0 3-1 7-5 11l-12 11c-1 1 1 5 1 5z"/>
  </g></svg>
</a>"""

THEME_KEY = "orca-config-cloud.theme"

# page() leaves this slot in every page; the server fills it when reset by email is on (#24).
FOOTER_SLOT = b"<!--footer-->"
FORGOT_FOOTER = b'<footer class="muted"><a href="/forgot?from=web">Forgot password?</a></footer>'


def _vars(values: dict, ctype: str) -> str:
    names = themes.THEME_VARS + tuple(k for k in themes.OPTIONAL_VARS if k in values)
    return "".join(f"{k}:{values[k]};" for k in names) + f"color-scheme:{ctype}"


def theme_css(imported) -> str:
    """Built-in Light (the default), Dark, Auto (Dark when the system is dark), and one rule per
    imported theme. Every value is a #rrggbb written by themes.py; every id matches ThemeStore.ID_RE."""
    light, dark = themes.BUILTIN["light"], themes.BUILTIN["dark"]
    rules = [f":root{{{_vars(light, 'light')}}}",
             f'@media (prefers-color-scheme:dark){{:root:not([data-theme]),:root[data-theme="auto"]{{{_vars(dark, 'dark')}}}}}',
             f':root[data-theme="dark"]{{{_vars(dark, 'dark')}}}']
    for t in imported:
        rules.append(f':root[data-theme="srv:{t["id"]}"]{{{_vars(t["vars"], t["type"])}}}')
    return "\n".join(rules)


def _theme_types(imported) -> str:
    """{"srv:<id>": "dark"|"light"}; safe inside <script> as page() keeps only ids matching THEME_ID"""
    return json.dumps({f"srv:{t['id']}": t["type"] for t in imported})


# Runs in <head>, before the page paints: apply the pick kept in this browser.
_HEAD_SCRIPT = ("(function(){var T=%s,c='auto';try{c=localStorage.getItem('" + THEME_KEY + "')||'auto'}catch(e){}"
                "if(c!=='light'&&c!=='dark'&&!(c in T))c='auto';document.documentElement.dataset.theme=c})();")

# The picker (select + light/dark toggle), "Use" buttons on /themes, and ?use=<id> after an import.
_BODY_SCRIPT = ("(function(){var T=%s,r=document.documentElement,s=document.getElementById('theme-sel'),"
                "b=document.getElementById('theme-toggle'),m=window.matchMedia&&matchMedia('(prefers-color-scheme:dark)');"
                "function dark(){var c=r.dataset.theme;return c in T?T[c]==='dark':c==='dark'||(c==='auto'&&!!m&&m.matches)}"
                "function set(c){try{localStorage.setItem('" + THEME_KEY + "',c)}catch(e){}r.dataset.theme=c;s.value=c;"
                "b.textContent=dark()?'\\u2600':'\\u263e'}"
                "var u=new URLSearchParams(location.search).get('use');set(u&&('srv:'+u) in T?'srv:'+u:r.dataset.theme);"
                "s.addEventListener('change',function(){if(s.value==='manage'){s.value=r.dataset.theme;location.href='/themes';return}set(s.value)});"
                "b.addEventListener('click',function(){set(dark()?'light':'dark')});"
                "for(const x of document.querySelectorAll('[data-use]'))x.addEventListener('click',function(){set(x.dataset.use)});"
                "if(m&&m.addEventListener)m.addEventListener('change',function(){set(r.dataset.theme)})})();")


def _theme_ctl(imported) -> str:
    opts = ['<option value="auto">Auto (system)</option>', '<option value="light">Light</option>',
            '<option value="dark">Dark</option>']
    if imported:
        opts.append('<optgroup label="Imported">' + "".join(
            f'<option value="srv:{escape(t["id"])}">{escape(t["name"])} ({t["type"]})</option>' for t in imported)
            + "</optgroup>")
    opts.append('<option value="manage">Import VS Code theme…</option>')
    return ('<span class="theme-ctl"><select id="theme-sel" aria-label="Theme" title="Theme">' + "".join(opts)
            + '</select><button type="button" id="theme-toggle" title="Light / dark" '
              'aria-label="toggle light or dark theme">\u263e</button></span>')


def page(title: str, body: str, imported=()) -> bytes:
    """imported: ThemeStore.for_page(), the themes offered besides the built-ins. One whose id,
    type or colours could not go into CSS as is gets left out."""
    imported = [t for t in imported if themes.safe_for_page(t)]
    types = _theme_types(imported)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · orca-config-cloud</title><style>{CSS}{theme_css(imported)}</style>
<script>{_HEAD_SCRIPT % types}</script></head>
<body><main><nav class="top"><a href="/">All presets</a>{_theme_ctl(imported)}{REPO_LINK}</nav>{body}{FOOTER_SLOT.decode()}</main>
<script>for(const t of document.querySelectorAll('time[datetime]'))t.textContent=new Date(t.dateTime).toLocaleString();</script>
<script>{_BODY_SCRIPT % types}</script>
</body></html>""".encode("utf-8")


def when(epoch: int) -> str:
    iso = dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc).isoformat()
    return f'<time datetime="{iso}">{escape(iso)}</time>'


def show(value) -> str:
    if value is None:
        return '<span class="muted">—</span>'
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return f"<code>{escape(text)}</code>"


def diff_contents(a: dict, b: dict) -> list:
    """[(key, old, new, "changed"|"removed"|"added")] for the keys that differ, by key."""
    rows = []
    for key in sorted(set(a) | set(b)):
        if key in a and key in b:
            if a[key] != b[key]:
                rows.append((key, a[key], b[key], "changed"))
        elif key in a:
            rows.append((key, a[key], None, "removed"))
        else:
            rows.append((key, None, b[key], "added"))
    return rows


INDEX_TABS = (("filament", "Filament"), ("process", "Process"), ("machine", "Machine"))
OTHER = "Other"


def _first_value(value):
    """The first element of a filament_type: a JSON list (system profile) or Orca's serialized string."""
    if isinstance(value, list):
        value = value[0] if value else None
    elif isinstance(value, str):
        parts = _split_serialized(value)
        value = parts[0] if parts else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def filament_type(content: dict, user_filaments: dict, system) -> str:
    """The preset's filament_type: its own value, else its parent's, following user presets
    by name and then Orca's system profiles. OTHER when nothing in the chain resolves."""
    seen = set()
    while True:
        own = _first_value(content.get("filament_type"))
        if own:
            return own
        parent = content.get("inherits") or ""
        if not parent or parent in seen:
            return OTHER
        seen.add(parent)
        if parent in user_filaments:
            content = user_filaments[parent]
            continue
        if system:
            real = system.parent_name("filament", parent, content.get("base_id") or "")
            if real:
                values, _ = system.effective("filament", real)
                return _first_value(values.get("filament_type")) or OTHER
        return OTHER


def _tab(href: str, label: str, selected: bool) -> str:
    return f'<a role="tab" href="{href}" aria-selected="{"true" if selected else "false"}">{label}</a>'


def index_page(profiles: list, system, folder: str = "filament", ftype: str = "", imported=()) -> bytes:
    """One tab per preset type (?type=filament|process|machine), Filament by default. The Filament
    tab has a sub-tab per filament_type (&ftype=PETG), All by default."""
    folder = folder if folder in dict(INDEX_TABS) else "filament"
    parts = ["<h1>Presets</h1>",
             f'<p class="muted">{len(profiles)} presets. Each change Orca syncs is a commit in the store.</p>']
    options = "".join(f'<option value="HEAD:{escape(p["id"])}">{escape(TYPE_FOLDERS[p["type"]])} / '
                      f'{escape(p["name"])}</option>' for p in profiles)
    if len(profiles) > 1:
        parts.append(f'<form action="/diff" method="get">Compare <select name="a">{options}</select> with '
                     f'<select name="b">{options}</select> <button>Compare</button></form>')
    parts.append('<nav class="tabs" role="tablist">')
    for name, label in INDEX_TABS:
        count = sum(1 for p in profiles if TYPE_FOLDERS[p["type"]] == name)
        parts.append(_tab(f"/?type={name}", f"{label} ({count})", name == folder))
    parts.append("</nav>")
    rows = [p for p in profiles if TYPE_FOLDERS[p["type"]] == folder]
    if folder == "filament" and rows:
        by_name = {p["name"]: p["content"] for p in rows}
        types = {p["id"]: filament_type(p["content"], by_name, system) for p in rows}
        names = sorted({t for t in types.values() if t != OTHER}, key=str.lower)
        names += [OTHER] if OTHER in types.values() else []
        ftype = ftype if ftype in names else ""
        parts.append('<nav class="tabs" role="tablist">')
        parts.append(_tab("/?type=filament", f"All ({len(rows)})", not ftype))
        for t in names:
            count = sum(1 for v in types.values() if v == t)
            parts.append(_tab(f"/?type=filament&amp;ftype={quote(t)}", f"{escape(t)} ({count})", t == ftype))
        parts.append("</nav>")
        if ftype:
            rows = [p for p in rows if types[p["id"]] == ftype]
    if not rows:
        parts.append(f'<p class="muted">No {escape(folder)} presets.</p>')
        return page("Presets", "".join(parts), imported)
    parts.append("<table><tr><th>Name</th><th>Inherits</th><th>Changed settings</th><th>Last change</th></tr>")
    for p in rows:
        changed = sum(1 for r in compute_overrides(p["content"], p["type"], system) if r["status"] != "same")
        parts.append(f'<tr><td><a href="/preset?id={quote(p["id"])}">{escape(p["name"])}</a></td>'
                     f'<td>{escape(p["content"].get("inherits", ""))}</td><td>{changed}</td>'
                     f'<td>{when(p["updated_time"])}</td></tr>')
    parts.append("</table>")
    return page("Presets", "".join(parts), imported)


TABS = ("overrides", "history")


def preset_page(rec: dict, history: list, system, tab: str = "overrides", imported=()) -> bytes:
    pid = rec["id"]
    tab = tab if tab in TABS else "overrides"
    rows = compute_overrides(rec["content"], rec["type"], system)
    changed = sum(1 for r in rows if r["status"] != "same")
    parts = [f"<h1>{escape(rec['name'])}</h1>",
             f'<p class="muted">{escape(TYPE_FOLDERS[rec["type"]])} · inherits '
             f'<b>{escape(rec["content"].get("inherits", "") or "nothing")}</b> · id <code>{escape(pid)}</code></p>',
             '<nav class="tabs" role="tablist">']
    for name, label in (("overrides", f"Overrides ({changed})"), ("history", f"History ({len(history)})")):
        parts.append(f'<a role="tab" href="/preset?id={quote(pid)}&amp;tab={name}" '
                     f'aria-selected="{"true" if name == tab else "false"}">{label}</a>')
    parts.append("</nav>")
    parts.append(_overrides_tab(rec, rows, system) if tab == "overrides" else _history_tab(pid, history))
    return page(rec["name"], "".join(parts), imported)


def _overrides_tab(rec, rows, system) -> str:
    parts = []
    parent = rec["content"].get("inherits") or ""
    if system is None or not len(system):
        parts.append('<p class="muted">No system profiles directory configured, so parent values are unknown.</p>')
    elif parent and any(r["status"] == "unresolved" for r in rows):
        parts.append(f'<p><b>The parent preset "{escape(parent)}" is not in the system profiles</b> of this '
                     'Orca version. It was probably renamed or removed upstream, so OrcaSlicer may not load '
                     'this preset as it was made.</p>')
    parts.append('<table class="overrides"><tr><th>Setting</th><th>This preset</th><th>Parent value</th>'
                 "<th>Set by</th><th></th></tr>")
    for r in rows:
        parts.append(f'<tr class="override {r["status"]}"><td>{escape(r["key"])}</td><td>{show(r["value"])}</td>'
                     f'<td>{show(r["parent_value"])}</td><td>{escape(r["parent_source"] or "")}</td>'
                     f'<td><span class="pill">{r["status"]}</span></td></tr>')
    parts.append("</table>")
    return "".join(parts)


def _history_tab(pid, history) -> str:
    parts = []
    if len(history) > 1:
        parts.append('<form action="/diff" method="get"><p class="muted">Pick two versions (A = older, '
                     'B = newer) and compare.</p>')
    parts.append('<ol class="history">')
    for i, h in enumerate(history):
        ref = f'{h["commit"]}:{pid}'
        radios = ""
        if len(history) > 1:
            radios = (f'<label>A <input type="radio" name="a" value="{escape(ref)}"{" checked" if i == 1 else ""}></label>'
                      f'<label>B <input type="radio" name="b" value="{escape(ref)}"{" checked" if i == 0 else ""}></label>')
        revert = ""
        if i > 0:
            revert = f'<button form="revert-{i}" title="Write this version as the newest one">Revert to this</button>'
        parts.append(f'<li class="version">{radios}<code>{escape(h["commit"][:10])}</code> {when(h["time"])} '
                     f'<span>{escape(h["subject"])}</span>{revert}</li>')
    parts.append("</ol>")
    if len(history) > 1:
        parts.append("<button>Compare A → B</button></form>")
    for i, h in enumerate(history):
        if i > 0:
            parts.append(f'<form id="revert-{i}" method="post" action="/revert">'
                         f'<input type="hidden" name="id" value="{escape(pid)}">'
                         f'<input type="hidden" name="commit" value="{escape(h["commit"])}"></form>')
    return "".join(parts)


def diff_page(a_label: str, a: dict, b_label: str, b: dict, imported=()) -> bytes:
    rows = diff_contents(a["content"], b["content"])
    parts = ["<h1>Compare</h1>",
             f"<p>A: <b>{escape(a['name'])}</b> <code>{escape(a_label)}</code><br>"
             f"B: <b>{escape(b['name'])}</b> <code>{escape(b_label)}</code></p>"]
    if not rows:
        parts.append("<p>No differences.</p>")
    else:
        parts.append("<table><tr><th>Setting</th><th>A</th><th>B</th></tr>")
        for key, old, new, kind in rows:
            parts.append(f'<tr class="{kind}"><td>{escape(key)}</td><td>{show(old)}</td><td>{show(new)}</td></tr>')
        parts.append("</table>")
    return page("Compare", "".join(parts), imported)


def themes_page(stored: list, imported, error: str = "", used: str = "") -> bytes:
    """/themes: import a VS Code colour theme by registry id, and the stored ones (use, delete)."""
    parts = ["<h1>Themes</h1>"]
    if error:
        parts.append(f'<p class="error">Import failed: {escape(error)}</p>')
    parts.append(
        '<p>The theme menu at the top right offers <b>Auto</b> (follows the system), <b>Light</b>, <b>Dark</b> '
        "and the themes imported here. The pick is kept in this browser only.</p>"
        '<h2>Import a VS Code colour theme</h2><form method="post" action="/themes/import">'
        '<p><input class="ref" name="ref" required spellcheck="false" placeholder="publisher.extension  or  '
        'https://vscodethemes.com/e/publisher.extension/theme"> <button>Import</button></p>'
        '<p class="muted">A vscodethemes.com, Marketplace or Open VSX link, or <code>publisher.extension</code>. '
        "The server downloads the extension (Open VSX first, then the Marketplace), reads only its theme "
        "colours, and keeps a copy in its state directory, so it works offline. Only colour values are used."
        "</p></form>")
    parts.append(f"<h2>Imported ({len(stored)})</h2>")
    if not stored:
        parts.append('<p class="muted">None yet.</p>')
    else:
        parts.append("<table><tr><th>Theme</th><th>Type</th><th>Extension</th><th></th></tr>")
        for t in stored:
            tid = escape(t["id"])
            mark = ' <span class="pill">just imported</span>' if t["id"] == used else ""
            parts.append(f'<tr><td>{escape(t["name"])}{mark}</td><td>{t["type"]}</td><td><code>{escape(t["extension"])}'
                         f'</code></td><td><button type="button" data-use="srv:{tid}">Use</button> '
                         f'<form method="post" action="/themes/delete" style="display:inline">'
                         f'<input type="hidden" name="id" value="{tid}"><button>Delete</button></form></td></tr>')
        parts.append("</table>")
    return page("Themes", "".join(parts), imported)


def choose_theme_page(r: dict, imported) -> bytes:
    """the extension holds several themes: pick one (preselected when the URL named it)"""
    n = len(r["choose"])
    pre = r["preselect"]
    note = (f'Preselected “{escape(r["choose"][pre]["label"])}” (matched the URL\'s theme by {escape(r["matched"])}).'
            if pre is not None else "Pick one.")
    parts = ["<h1>Pick a theme</h1>", f'<p>{escape(r["extension"])} has {n} themes. {note}</p>',
             '<form method="post" action="/themes/import">',
             f'<input type="hidden" name="ref" value="{escape(r["ref"])}">']
    for t in r["choose"]:
        checked = " checked" if t["index"] == pre else ""
        parts.append(f'<label class="theme-pick"><input type="radio" name="theme" required value="{t["index"]}"{checked}>'
                     f' {escape(t["label"])} <span class="muted">{escape(t["uiTheme"])}</span></label>')
    parts.append('<p><button>Import</button> <a href="/themes">Cancel</a></p></form>')
    return page("Pick a theme", "".join(parts), imported)


def handoff_page() -> bytes:
    return page("orca-config-cloud", "<h1>Your presets live on your own server</h1>"
                "<p>Orca syncs them here. To browse their history and overrides, open "
                '<a href="/">the preset browser</a> in a web browser and sign in with the same account.</p>')


def history_json(history: list) -> bytes:
    return json.dumps(history).encode()


def compare_link(a: str, b: str) -> str:
    return "/diff?" + urlencode({"a": a, "b": b})
