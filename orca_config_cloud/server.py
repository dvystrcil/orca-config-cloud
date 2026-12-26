"""An OrcaCloud-compatible server for OrcaSlicer's own preset sync, plus a web UI.

Point OrcaSlicer at it in OrcaSlicer.conf ("app" section): orca_api_url, orca_auth_url and
orca_cloud_url all set to this server's base URL. One server answers all three.

API (OrcaSlicer v2.5.3 client): /api/v1/health, /api/v1/sync/{pull,push,force-push,delete},
/auth/v1/{token,logout}, /orcaslicer-login; /api/v1/subscriptions, /api/v1/plugins/*,
/api/v1/printers answer an empty list. Web UI (HTTP Basic auth, same users): /, /preset,
/diff, /revert, /ui/api/history, /themes, /themes/import, /themes/delete.
Password reset by email (only with a mail sender configured; 404 otherwise): /forgot, /reset.
"""

from __future__ import annotations

import base64
import json
import logging
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import web
from . import reset_pages
from .auth import RESET_TTL, AuthError
from .cloudstore import BadRequest, is_uuid
from .login_page import login_html
from .overrides import SystemProfiles
from .ratelimit import RateLimits, client_ip
from .resetmail import ResetMailer
from .themeimport import ThemeImportError, ThemeStore

MAX_BODY = 2 * 1024 * 1024  # the client refuses anything over 1 MB itself
log = logging.getLogger("orca_config_cloud.server")

EMPTY_LIST_PATHS = ("/api/v1/subscriptions", "/api/v1/plugins/subscriptions", "/api/v1/plugins/mine",
                    "/api/v1/plugins", "/api/v1/printers")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, store, auth, system=None, themes=None, trusted_proxies=0, mail_sender=None,
                 public_url=None):
        super().__init__(addr, Handler)
        self.store, self.auth, self.system = store, auth, system
        self.themes = themes or ThemeStore(None)
        self.limits = RateLimits(clock=auth.clock)
        self.trusted_proxies = trusted_proxies  # proxy hops whose X-Forwarded-For entries are believed
        # Password reset by email (#24): None = off (no links, /forgot and /reset are 404).
        self.reset_mail = None
        if mail_sender is not None:
            if not public_url:
                raise ValueError("a mail sender needs public_url for the reset link")
            self.reset_mail = ResetMailer(auth, mail_sender, public_url, RESET_TTL // 60)


def make_server(addr, store, auth, profiles_dir=None, system=None, themes_dir=None, trusted_proxies=0,
                mail_sender=None, public_url=None) -> Server:
    """themes_dir: where imported web UI themes are kept (under the state dir, never the store).
    mail_sender + public_url turn on password reset by email."""
    if system is None and profiles_dir:
        system = SystemProfiles(profiles_dir, require=True)
    return Server(addr, store, auth, system, ThemeStore(themes_dir), trusted_proxies, mail_sender, public_url)


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    server_version = "orca-config-cloud"

    def log_message(self, fmt, *args):
        # Never log query strings: they can hold ids, never tokens, but keep logs plain.
        log.info("%s %s %s", self.command, urlsplit(self.path).path, args[1] if len(args) > 1 else "")

    # -- responses --------------------------------------------------------------------------
    def _send(self, status, body: bytes = b"", ctype="application/json", headers=None):
        self.send_response(status)
        if body or status not in (204, 304):
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _html(self, body: bytes, status=200, headers=None):
        if self.server.reset_mail is not None:
            body = body.replace(web.FOOTER_SLOT, web.FORGOT_FOOTER, 1)
        self._send(status, body, "text/html; charset=utf-8",
                   {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                    "script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'",
                    "X-Frame-Options": "DENY", **(headers or {})})

    def _error(self, status, code, message, headers=None):
        body = json.dumps({"error_code": code, "msg": message, "status": "failed"}).encode()
        self._send(status, body, headers=headers)

    def _too_many(self, wait, as_json=True):
        """429, the same for every username, so it never tells which ones exist."""
        headers = {"Retry-After": str(wait)}
        if as_json:
            return self._error(429, "too_many_requests", "Too many attempts. Try again later.", headers)
        return self._send(429, b"Too many sign-in attempts. Try again later.", "text/plain", headers)

    def _client_ip(self):
        forwarded = ",".join(self.headers.get_all("X-Forwarded-For") or [])
        return client_ip(self.client_address[0], forwarded, self.server.trusted_proxies)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise BadRequest("body too large")
        return self.rfile.read(length) if length else b""

    def _json_body(self):
        raw = self._body()
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise BadRequest("body is not JSON")

    # -- auth helpers -----------------------------------------------------------------------
    def _bearer_user(self):
        h = self.headers.get("Authorization", "")
        return self.server.auth.verify_access(h[7:]) if h.startswith("Bearer ") else None

    def _basic_user(self):
        """(user, 0) when signed in, (None, 0) to ask for a password, (None, seconds) when
        rate limited. Only a wrong password counts; no header at all is the browser's first try."""
        h = self.headers.get("Authorization", "")
        if not h.startswith("Basic "):
            return None, 0
        try:
            username, _, password = base64.b64decode(h[6:]).decode().partition(":")
        except (ValueError, UnicodeDecodeError):
            username, password = None, None
        return self._checked_login(username, password)

    def _checked_login(self, username, password):
        """check_password behind the login rate limit: (user or None, retry_after)."""
        limit, ip = self.server.limits.login, self._client_ip()
        wait = limit.retry_after(ip, username)
        if wait:
            return None, wait
        user = self.server.auth.check_password(username, password) if username is not None else None
        if user is None:
            limit.record(ip, username)
        return user, 0

    def _need_basic(self):
        # The browser shows this page when the user cancels its password prompt.
        self._html(reset_pages.sign_in_required_page(forgot=self.server.reset_mail is not None), 401,
                   {"WWW-Authenticate": 'Basic realm="orca-config-cloud", charset="UTF-8"'})

    def _same_origin(self) -> bool:
        """Refuse cross-site form posts (Basic credentials are sent by the browser anyway)."""
        origin = self.headers.get("Origin")
        if not origin or origin == "null":
            return origin is None
        return urlsplit(origin).netloc == self.headers.get("Host")

    # -- dispatch ---------------------------------------------------------------------------
    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        url = urlsplit(self.path)
        path, query = url.path, {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            if path.startswith("/api/") or path.startswith("/auth/"):
                self._api(method, path, query)
            elif path == "/orcaslicer-login" and method == "GET":
                self._send(200, login_html(forgot=self.server.reset_mail is not None), "text/html; charset=utf-8")
            elif path in ("/forgot", "/reset"):
                self._reset_flow(method, path, query)
            else:
                self._ui(method, path, query)
        except BadRequest as e:
            self._error(400, "bad_request", str(e))
        except Exception:  # noqa: BLE001 - one bad request must not kill the thread pool
            log.exception("request failed: %s %s", method, path)
            self._error(500, "internal", "internal error")

    # -- API --------------------------------------------------------------------------------
    def _api(self, method, path, query):
        store, auth = self.server.store, self.server.auth
        if path == "/api/v1/health":
            return self._json(200, {"status": "ok"})

        if path == "/auth/handoff" and method == "GET":
            # Orca's home page shows {cloud}/auth/handoff?next=... in its cloud pane.
            return self._send(200, web.handoff_page(), "text/html; charset=utf-8")

        if path == "/auth/v1/authorize" and method == "POST":
            b = self._json_body()
            username = b.get("username") if isinstance(b.get("username"), str) else None
            limit, ip = self.server.limits.login, self._client_ip()
            wait = limit.retry_after(ip, username)
            if wait:
                return self._too_many(wait)
            try:
                code = auth.authorize(username, b.get("password"), b.get("code_challenge"),
                                      b.get("code_challenge_method", "S256"))
            except AuthError as e:
                if e.code == "invalid_credentials":
                    limit.record(ip, username)
                    return self._error(401, e.code, e.message)
                return self._error(400, e.code, e.message)
            return self._json(200, {"code": code})

        if path == "/auth/v1/token" and method == "POST":
            b = self._json_body()
            grant = query.get("grant_type")
            if grant == "pkce":
                try:
                    return self._json(200, auth.exchange(b.get("auth_code"), b.get("code_verifier")))
                except AuthError as e:
                    return self._error(400, e.code, e.message)
            if grant == "refresh_token":
                session = auth.refresh(b.get("refresh_token"))
                if session is None:
                    return self._error(400, "refresh_token_not_found", "Invalid Refresh Token")
                return self._json(200, session)
            return self._error(400, "unsupported_grant_type", "unsupported grant_type")

        user = self._bearer_user()
        if user is None:
            return self._error(401, "unauthorized", "missing or invalid token")

        if path == "/auth/v1/logout" and method == "POST":
            self._body()
            auth.logout(user)
            return self._send(204)
        if path == "/api/v1/sync/pull" and method == "GET":
            cursor = query.get("cursor")
            if cursor is not None and not cursor.isdigit():
                raise BadRequest("cursor must be a number")
            return self._json(200, store.pull(cursor))
        if path in ("/api/v1/sync/push", "/api/v1/sync/force-push") and method == "POST":
            b = self._json_body()
            status, body = store.push(b.get("id"), b.get("name"), b.get("content"),
                                      b.get("original_updated_time"), force=path.endswith("force-push"))
            return self._json(status, body)
        if path == "/api/v1/sync/delete" and method == "DELETE":
            pid = query.get("id")
            if query.get("resource") != "profiles" or not is_uuid(pid):
                raise BadRequest("resource=profiles and a UUID id are required")
            status = store.delete(pid)
            return self._json(200, {"status": "ok"}) if status == 200 else self._send(204)
        if method == "GET" and any(path == p or path.startswith(p + "/") for p in EMPTY_LIST_PATHS):
            return self._json(200, {"data": [], "total": 0})
        if method == "DELETE" and path.startswith("/api/v1/plugins/subscriptions"):
            return self._json(200, {"data": []})
        return self._error(404, "not_found", "not implemented by orca-config-cloud")

    # -- password reset by email (#24) ------------------------------------------------------
    def _reset_html(self, body: bytes, status=200):
        # The reset link carries its token in the URL: never send it to another site as a Referer.
        # Not "no-referrer": browsers then post the form with "Origin: null", which _same_origin refuses.
        self._html(body, status, {"Referrer-Policy": "same-origin"})

    def _reset_flow(self, method, path, query):
        mailer = self.server.reset_mail
        if mailer is None:
            return self._error(404, "not_found", "password reset by email is not configured")
        if method == "GET" and path == "/forgot":
            return self._reset_html(reset_pages.forgot_page(query.get("from") == "web"))
        if method == "POST" and path == "/forgot":
            if not self._same_origin():
                return self._error(403, "forbidden", "cross-site request refused")
            form = self._form()
            username = form.get("username", "")
            wait = self.server.limits.forgot.attempt(self._client_ip(), username)
            if wait:
                return self._too_many(wait, as_json=False)
            mailer.request(username)  # lookup and mail off this thread: the same answer, the same time
            return self._reset_html(reset_pages.forgot_sent_page(form.get("from") == "web"))
        if method == "GET" and path == "/reset":
            token = query.get("token", "")
            if not self.server.auth.reset_token_valid(token):
                return self._reset_html(reset_pages.reset_failed_page(
                    "This link has expired or was already used."), 400)
            return self._reset_html(reset_pages.reset_page(token))
        if method == "POST" and path == "/reset":
            if not self._same_origin():
                return self._error(403, "forbidden", "cross-site request refused")
            wait = self.server.limits.reset.attempt(self._client_ip())
            if wait:
                return self._too_many(wait, as_json=False)
            form = self._form()
            token, p1, p2 = form.get("token", ""), form.get("password", ""), form.get("password2", "")
            auth = self.server.auth
            was_valid = auth.reset_token_valid(token)
            # Spent on this POST whatever happens; a mismatch sets no password ("" is refused).
            user = auth.reset_password(token, p1 if p1 == p2 else "")
            if user is not None:
                log.info("password reset by email done")
                return self._reset_html(reset_pages.reset_done_page())
            reason = ("The two passwords did not match, or were empty. The link works once: ask for a new one."
                      if was_valid else "This link has expired or was already used.")
            return self._reset_html(reset_pages.reset_failed_page(reason), 400)
        return self._error(404, "not_found", "not found")

    # -- web UI -----------------------------------------------------------------------------
    def _form(self):
        return {k: v[-1] for k, v in parse_qs(self._body().decode("utf-8", "replace")).items()}

    def _ui(self, method, path, query):
        user, wait = self._basic_user()
        if wait:
            return self._too_many(wait, as_json=False)
        if user is None:
            return self._need_basic()
        store, system, themes = self.server.store, self.server.system, self.server.themes
        imported = themes.for_page()

        if method == "GET" and path == "/":
            return self._html(web.index_page(store.profiles(), system, query.get("type", "filament"),
                                             query.get("ftype", ""), imported))
        if method == "GET" and path == "/preset":
            rec = store.get(query.get("id", ""))
            if rec is None:
                return self._html(web.page("Not found", "<h1>No such preset</h1>", imported), 404)
            return self._html(web.preset_page(rec, store.history(rec["id"]), system, query.get("tab", "overrides"),
                                              imported))
        if method == "GET" and path == "/ui/api/history":
            return self._json(200, store.history(query.get("id", "")))
        if method == "GET" and path == "/diff":
            sides = []
            for side in ("a", "b"):
                rev, _, pid = query.get(side, "").partition(":")
                rec = store.read_version(rev, pid) if is_uuid(pid) else None
                if rec is None:
                    return self._html(web.page("Not found", f"<h1>Version {side.upper()} not found</h1>", imported), 404)
                sides.append((f"{rev[:10]}", rec))
            (al, a), (bl, b) = sides
            return self._html(web.diff_page(al, a, bl, b, imported))
        if method == "POST" and path == "/revert":
            if not self._same_origin():
                return self._error(403, "forbidden", "cross-site request refused")
            form = self._form()
            pid, commit = form.get("id", ""), form.get("commit", "")
            if not is_uuid(pid):
                raise BadRequest("bad id")
            store.revert(pid, commit)
            return self._send(303, b"", "text/plain", {"Location": f"/preset?id={pid}&tab=history"})
        if method == "GET" and path == "/themes":
            return self._html(web.themes_page(themes.list(), imported, used=query.get("use", "")))
        if method == "POST" and path == "/themes/import":
            if not self._same_origin():
                return self._error(403, "forbidden", "cross-site request refused")
            return self._import_theme(themes, self._form(), imported)
        if method == "POST" and path == "/themes/delete":
            if not self._same_origin():
                return self._error(403, "forbidden", "cross-site request refused")
            if not themes.delete(self._form().get("id", "")):
                return self._html(web.page("Not found", "<h1>No such theme</h1>", imported), 404)
            return self._send(303, b"", "text/plain", {"Location": "/themes"})
        return self._html(web.page("Not found", "<h1>Not found</h1>", imported), 404)

    def _import_theme(self, themes, form, imported):
        """fetch the extension (themeimport.py: https to the registries only, capped, time-limited)"""
        index = form.get("theme")
        try:
            if index is not None and not index.isdigit():
                raise ThemeImportError("pick a theme from the list")
            kind, r = themes.import_(form.get("ref", ""), None if index is None else int(index))
        except ThemeImportError as e:
            log.info("theme import refused: %s", e)
            return self._html(web.themes_page(themes.list(), imported, error=str(e)), 400)
        if kind == "choose":
            return self._html(web.choose_theme_page(r, imported))
        log.info("theme imported: %s from %s", r["id"], r["source"]["extension"])
        return self._send(303, b"", "text/plain", {"Location": f"/themes?use={r['id']}"})


def serve(host, port, store, auth, profiles_dir=None, system=None, themes_dir=None, trusted_proxies=0,
          mail_sender=None, public_url=None):
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(message)s")
    httpd = make_server((host, port), store, auth, profiles_dir, system, themes_dir, trusted_proxies,
                        mail_sender, public_url)
    n = len(httpd.system) if httpd.system else 0
    log.info("orca-config-cloud server on %s:%d (store %s, %d system presets)", host, port, store.repo_dir, n)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
