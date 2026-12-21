"""The pages of password reset by email (#24): /forgot, /reset and the web UI's 401.

/forgot is opened from OrcaSlicer's login WebView or from a browser; /reset from the mailed
link in any browser. They look like /orcaslicer-login: one small form, no external assets.
"""

from __future__ import annotations

from html import escape

STYLE = """body{margin:0;font:15px/1.5 system-ui,sans-serif;background:#fbfaf7;color:#1d1d1b;display:grid;place-items:center;min-height:100vh}
main{width:320px;display:grid;gap:10px}form{display:grid;gap:10px}h1{font-size:20px;margin:0}input,button{font:inherit;padding:8px}
button{background:#0b6e4f;color:#fff;border:0;border-radius:4px;cursor:pointer}a{color:#0b6e4f}
.msg{min-height:1.5em;color:#a33}.muted{color:#6b6a65;font-size:13px}"""

SENT = "If that account has an email address, a link is on its way."
DONE = "Password changed. Sign in again in OrcaSlicer."


def _page(title: str, body: str, script: str = "") -> bytes:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>{escape(title)} · orca-config-cloud</title>
<style>{STYLE}</style></head>
<body><main>{body}</main>{f"<script>{script}</script>" if script else ""}</body></html>
""".encode("utf-8")


def back_link(web: bool) -> str:
    """Where "Back to sign in" goes: the web UI, or OrcaSlicer's login page."""
    return "/" if web else "/orcaslicer-login"


def forgot_page(web: bool) -> bytes:
    return _page("Forgot password", f"""<h1>Forgot your password?</h1>
<p class="muted">Type your username. If the account has an address on file, a link to choose a new
password is mailed to it.</p>
<form method="post" action="/forgot">
<input type="hidden" name="from" value="{"web" if web else ""}">
<input name="username" autocomplete="username" placeholder="Username" required>
<button>Send the link</button></form>
<a href="{back_link(web)}">Back to sign in</a>""")


def forgot_sent_page(web: bool) -> bytes:
    return _page("Check your mail", f"""<h1>Check your mail</h1><p>{SENT}</p>
<p class="muted">The link works once, for 30 minutes.</p>
<a href="{back_link(web)}">Back to sign in</a>""")


# The link is spent by any POST, so the page checks first that both passwords match.
_RESET_SCRIPT = """document.getElementById('f').addEventListener('submit',function(e){
var a=document.getElementById('p1').value,b=document.getElementById('p2').value,m=document.getElementById('msg');
if(!a){e.preventDefault();m.textContent='Type a new password.';}
else if(a!==b){e.preventDefault();m.textContent='The two passwords do not match.';}});"""


def reset_page(token: str) -> bytes:
    return _page("Choose a new password", f"""<h1>Choose a new password</h1>
<form id="f" method="post" action="/reset">
<input type="hidden" name="token" value="{escape(token)}">
<input id="p1" type="password" name="password" autocomplete="new-password" placeholder="New password" required>
<input id="p2" type="password" name="password2" autocomplete="new-password" placeholder="New password again" required>
<button>Change password</button><div id="msg" class="msg"></div></form>""", _RESET_SCRIPT)


def reset_failed_page(reason: str) -> bytes:
    return _page("Link not valid", f"""<h1>That did not work</h1><p>{escape(reason)}</p>
<a href="/forgot">Ask for a new link</a>""")


def reset_done_page() -> bytes:
    return _page("Password changed", f"<h1>Password changed</h1><p>{DONE}</p>")


def sign_in_required_page(forgot: bool) -> bytes:
    """The web UI's 401: the browser shows it when the user cancels its password prompt."""
    link = '<a href="/forgot?from=web">Forgot password?</a>' if forgot else ""
    return _page("Sign in required", "<h1>Sign in required</h1>"
                 f"<p>Reload the page and sign in with your orca-config-cloud account.</p>{link}")
