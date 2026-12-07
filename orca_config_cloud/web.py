"""Server-rendered HTML for the preset browser: no JavaScript framework, no external assets."""

from __future__ import annotations

import datetime as dt
import json
from html import escape
from urllib.parse import quote, urlencode

from .cloudstore import TYPE_FOLDERS
from .overrides import _split_serialized, compute_overrides

CSS = """
:root{--bg:#fbfaf7;--fg:#1d1d1b;--muted:#6b6a65;--line:#e4e1d8;--accent:#0b6e4f;--add:#e6f4ea;--del:#fce8e6;--chg:#fff4d6}
@media (prefers-color-scheme:dark){:root{--bg:#161614;--fg:#ecebe6;--muted:#9c9a92;--line:#33322e;--accent:#4fc39a;--add:#1d3326;--del:#3a2220;--chg:#3a3218}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px}a{color:var(--accent)}h1{font-size:22px;margin:0 0 4px}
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
"""


def page(title: str, body: str) -> bytes:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · orca-config-cloud</title><style>{CSS}</style></head>
<body><main><nav><a href="/">All presets</a></nav>{body}</main>
<script>for(const t of document.querySelectorAll('time[datetime]'))t.textContent=new Date(t.dateTime).toLocaleString();</script>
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


def index_page(profiles: list, system, folder: str = "filament", ftype: str = "") -> bytes:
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
        return page("Presets", "".join(parts))
    parts.append("<table><tr><th>Name</th><th>Inherits</th><th>Changed settings</th><th>Last change</th></tr>")
    for p in rows:
        changed = sum(1 for r in compute_overrides(p["content"], p["type"], system) if r["status"] != "same")
        parts.append(f'<tr><td><a href="/preset?id={quote(p["id"])}">{escape(p["name"])}</a></td>'
                     f'<td>{escape(p["content"].get("inherits", ""))}</td><td>{changed}</td>'
                     f'<td>{when(p["updated_time"])}</td></tr>')
    parts.append("</table>")
    return page("Presets", "".join(parts))


TABS = ("overrides", "history")


def preset_page(rec: dict, history: list, system, tab: str = "overrides") -> bytes:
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
    return page(rec["name"], "".join(parts))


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


def diff_page(a_label: str, a: dict, b_label: str, b: dict) -> bytes:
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
    return page("Compare", "".join(parts))


def handoff_page() -> bytes:
    return page("orca-config-cloud", "<h1>Your presets live on your own server</h1>"
                "<p>Orca syncs them here. To browse their history and overrides, open "
                '<a href="/">the preset browser</a> in a web browser and sign in with the same account.</p>')


def history_json(history: list) -> bytes:
    return json.dumps(history).encode()


def compare_link(a: str, b: str) -> str:
    return "/diff?" + urlencode({"a": a, "b": b})
