"""AC2: login and tokens, shaped like the Supabase GoTrue responses OrcaSlicer v2.5.3 parses
(OrcaCloudServiceAgent.cpp: exchange_auth_code, refresh_session_with_token, set_user_session,
decode_jwt_expiry; WebUserLoginDialog.cpp: get_login_cmd / user_login)."""

import base64
import json
import unittest

from orca_config_cloud.auth import Auth, User, hash_password, verify_password
from tests.server_helpers import PASSWORD, USERNAME, ServerCase, pkce_pair


def jwt_claims(token):
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


class PasswordTest(unittest.TestCase):
    def test_hash_round_trip(self):
        h = hash_password("s3cret", iterations=1000)
        self.assertTrue(verify_password("s3cret", h))
        self.assertFalse(verify_password("wrong", h))
        self.assertNotIn("s3cret", h)


class UnknownUserTimingTest(unittest.TestCase):
    """An unknown user must cost the same PBKDF2 work as a real one (#27)."""

    def test_unknown_user_dummy_hash_uses_real_iterations(self):
        from orca_config_cloud import auth
        algo, iterations, _salt, _dk = auth.dummy_hash().split("$")
        self.assertEqual(algo, "pbkdf2_sha256")
        self.assertEqual(int(iterations), auth.PBKDF2_ITERATIONS)

    def test_unknown_user_dummy_hash_is_built_once_per_process(self):
        from orca_config_cloud import auth
        self.assertIs(auth.dummy_hash(), auth.dummy_hash())

    def test_unknown_user_returns_none_after_verifying_the_dummy(self):
        import tempfile
        from unittest import mock
        from orca_config_cloud import auth
        with tempfile.TemporaryDirectory() as d:
            a = Auth([User("someone", hash_password("pw", iterations=1000))], b"k" * 32,
                     f"{d}/state.json")
            with mock.patch.object(auth, "verify_password", wraps=auth.verify_password) as spy:
                self.assertIsNone(a.check_password("nobody", "pw"))
            spy.assert_called_once_with("pw", auth.dummy_hash())


class AuthFlowTest(ServerCase, unittest.TestCase):
    def test_pkce_login_returns_a_gotrue_session(self):
        s = self.login_session()
        self.assertEqual(s["token_type"], "bearer")
        self.assertTrue(s["refresh_token"])
        self.assertTrue(s["user"]["id"])
        self.assertEqual(s["user"]["user_metadata"]["username"], USERNAME)
        self.assertEqual(s["user"]["user_metadata"]["display_name"], "The Owner")
        claims = jwt_claims(s["access_token"])
        self.assertEqual(claims["sub"], s["user"]["id"])
        self.assertEqual(claims["exp"], self.clock.now + s["expires_in"])

    def test_wrong_password_gets_no_code(self):
        _, challenge = pkce_pair()
        st, _ = self.request("POST", "/auth/v1/authorize", {
            "username": USERNAME, "password": "nope", "code_challenge": challenge, "code_challenge_method": "S256"})
        self.assertEqual(st, 401)

    def test_code_needs_the_matching_verifier_and_works_once(self):
        verifier, challenge = pkce_pair()
        _, body = self.request("POST", "/auth/v1/authorize", {
            "username": USERNAME, "password": PASSWORD, "code_challenge": challenge, "code_challenge_method": "S256"})
        st, _ = self.request("POST", "/auth/v1/token?grant_type=pkce",
                             {"auth_code": body["code"], "code_verifier": "wrong-verifier"})
        self.assertEqual(st, 400)
        st, _ = self.request("POST", "/auth/v1/token?grant_type=pkce",
                             {"auth_code": body["code"], "code_verifier": verifier})
        self.assertEqual(st, 400, "a code that failed once is spent")

    def test_code_expires(self):
        verifier, challenge = pkce_pair()
        _, body = self.request("POST", "/auth/v1/authorize", {
            "username": USERNAME, "password": PASSWORD, "code_challenge": challenge, "code_challenge_method": "S256"})
        self.clock.now += 301
        st, _ = self.request("POST", "/auth/v1/token?grant_type=pkce",
                             {"auth_code": body["code"], "code_verifier": verifier})
        self.assertEqual(st, 400)

    def test_token_with_a_forged_signature_is_401(self):
        s = self.login_session()
        header, payload, _ = s["access_token"].split(".")
        forged = f"{header}.{payload}.{'A' * 43}"
        st, _ = self.request("GET", "/api/v1/sync/pull", headers={"Authorization": f"Bearer {forged}"})
        self.assertEqual(st, 401)

    def test_expired_access_token_is_401(self):
        s = self.login_session()
        self.clock.now += s["expires_in"] + 1
        st, _ = self.request("GET", "/api/v1/sync/pull", headers=self.bearer(s))
        self.assertEqual(st, 401)

    def test_refresh_rotates_the_token(self):
        s = self.login_session()
        self.clock.now += 100
        st, s2 = self.request("POST", "/auth/v1/token?grant_type=refresh_token", {"refresh_token": s["refresh_token"]})
        self.assertEqual(st, 200)
        self.assertNotEqual(s2["refresh_token"], s["refresh_token"])
        self.assertEqual(s2["user"]["id"], s["user"]["id"])
        st, _ = self.request("GET", "/api/v1/sync/pull", headers=self.bearer(s2))
        self.assertEqual(st, 200)

    def test_reused_refresh_token_inside_grace_gets_the_same_successor(self):
        # Two Orca instances can race on one refresh token (OrcaCloudServiceAgent.cpp token_lock_path).
        s = self.login_session()
        _, a = self.request("POST", "/auth/v1/token?grant_type=refresh_token", {"refresh_token": s["refresh_token"]})
        self.clock.now += 5
        st, b = self.request("POST", "/auth/v1/token?grant_type=refresh_token", {"refresh_token": s["refresh_token"]})
        self.assertEqual(st, 200)
        self.assertEqual(a["refresh_token"], b["refresh_token"])

    def test_reused_refresh_token_after_grace_is_rejected(self):
        s = self.login_session()
        self.request("POST", "/auth/v1/token?grant_type=refresh_token", {"refresh_token": s["refresh_token"]})
        self.clock.now += 120
        st, body = self.request("POST", "/auth/v1/token?grant_type=refresh_token", {"refresh_token": s["refresh_token"]})
        self.assertEqual(st, 400)
        self.assertIn("error_code", body)

    def test_refresh_tokens_survive_a_restart(self):
        s = self.login_session()
        again = Auth([User(USERNAME, hash_password(PASSWORD, iterations=1000), "The Owner")],
                     secret=b"x" * 32, state_file=self.auth.state_file, clock=self.clock)
        self.assertIsNotNone(again.refresh(s["refresh_token"]))

    def test_logout_revokes_refresh_tokens(self):
        s = self.login_session()
        st, _ = self.request("POST", "/auth/v1/logout", {}, self.bearer(s))
        self.assertIn(st, (200, 204))
        st, _ = self.request("POST", "/auth/v1/token?grant_type=refresh_token", {"refresh_token": s["refresh_token"]})
        self.assertEqual(st, 400)

    def test_login_page_speaks_the_webview_protocol(self):
        st, html = self.request("GET", "/orcaslicer-login", raw=True)
        self.assertEqual(st, 200)
        for marker in ('"get_login_cmd"', '"user_login"', "window.wx.postMessage", "login_config",
                       "/auth/v1/authorize"):
            self.assertIn(marker, html)


if __name__ == "__main__":
    unittest.main()
