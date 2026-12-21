"""The /orcaslicer-login page. OrcaSlicer opens it in its login WebView
(OrcaCloudServiceAgent::get_cloud_login_url) and talks to it with messages
(src/slic3r/GUI/WebUserLoginDialog.cpp, ZUserLogin::OnScriptMessage):

1. the page posts {"command":"get_login_cmd"} through window.wx.postMessage;
2. the app answers with window.postMessage({action:"login_config", pkce:{code_challenge,
   state, ...}}, '*');
3. the page signs the user in here (POST /auth/v1/authorize) and gets a one-time code;
4. the page posts {"command":"user_login","data":{"code","state"}}; the app exchanges the code
   with its PKCE verifier at /auth/v1/token?grant_type=pkce.

The password never reaches the app, and the code is useless without the app's verifier.
"""

LOGIN_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in · orca-config-cloud</title>
<style>
body{margin:0;font:15px/1.5 system-ui,sans-serif;background:#fbfaf7;color:#1d1d1b;display:grid;place-items:center;min-height:100vh}
form{width:320px;display:grid;gap:10px}h1{font-size:20px;margin:0}input,button{font:inherit;padding:8px}
button{background:#0b6e4f;color:#fff;border:0;border-radius:4px;cursor:pointer}button:disabled{opacity:.5}
#msg{min-height:1.5em;color:#a33}.muted{color:#6b6a65;font-size:13px}
</style></head>
<body>
<form id="f">
  <h1>Sign in to your preset store</h1>
  <p class="muted">orca-config-cloud: your presets, on your own server.</p>
  <input id="u" autocomplete="username" placeholder="Username" required>
  <input id="p" type="password" autocomplete="current-password" placeholder="Password" required>
  <button id="b" disabled>Sign in</button>
  <!--forgot-->
  <div id="msg"></div>
</form>
<script>
let cfg = null;
const msg = t => document.getElementById('msg').textContent = t;
function send(o) {
  if (window.wx && typeof window.wx.postMessage === 'function') window.wx.postMessage(JSON.stringify(o));
}
window.addEventListener('message', e => {
  let d = e.data;
  if (typeof d === 'string') { try { d = JSON.parse(d); } catch (_) { return; } }
  if (d && d.action === 'login_config' && d.pkce) { cfg = d; document.getElementById('b').disabled = false; msg(''); }
});
if (window.wx) send({command: "get_login_cmd"});
else msg('Open this page from OrcaSlicer (Login) to sign in.');
document.getElementById('f').addEventListener('submit', async ev => {
  ev.preventDefault();
  if (!cfg) return;
  msg('');
  const r = await fetch('/auth/v1/authorize', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({username: document.getElementById('u').value, password: document.getElementById('p').value,
      code_challenge: cfg.pkce.code_challenge, code_challenge_method: cfg.pkce.code_challenge_method || 'S256'})});
  if (!r.ok) { msg('Wrong username or password.'); return; }
  const {code} = await r.json();
  send({command: "user_login", data: {code: code, state: cfg.pkce.state}});
});
</script>
</body></html>
"""

FORGOT_LINK = '<a href="/forgot" style="color:#0b6e4f;font-size:13px">Forgot password?</a>'


def login_html(forgot: bool) -> bytes:
    """The page, with a "Forgot password?" link under Sign in when reset by email is on (#24)."""
    return LOGIN_HTML.replace("<!--forgot-->", FORGOT_LINK if forgot else "").encode()
