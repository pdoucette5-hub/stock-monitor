"""App session tokens that keep a sign-in for SESSION_DAYS."""

import unittest
from unittest import mock

import backend.auth as auth


class SessionTokenTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(auth, "SESSION_SECRET", "test-secret")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_round_trip_and_30_day_expiry(self):
        session = auth.issue_session_token({"email": "a@example.com", "name": "A"}, now=1_000_000)
        self.assertEqual(session["expires_at"], 1_000_000 + auth.SESSION_DAYS * 86400)
        claims = auth.verify_session_token(session["token"], now=1_000_000 + 29 * 86400)
        self.assertEqual(claims["email"], "a@example.com")

    def test_expired_token_rejected(self):
        session = auth.issue_session_token({"email": "a@example.com"}, now=1_000_000)
        self.assertIsNone(auth.verify_session_token(session["token"], now=session["expires_at"] + 1))

    def test_tampered_token_rejected(self):
        token = auth.issue_session_token({"email": "a@example.com"}, now=1_000_000)["token"]
        header, payload, signature = token.split(".")
        forged = auth._b64(auth.json.dumps({"iss": "stock-monitor", "email": "evil@example.com", "exp": 9e9}).encode())
        self.assertIsNone(auth.verify_session_token(f"{header}.{forged}.{signature}", now=1_000_000))

    def test_other_key_rejected(self):
        token = auth.issue_session_token({"email": "a@example.com"}, now=1_000_000)["token"]
        with mock.patch.object(auth, "SESSION_SECRET", "different"):
            self.assertIsNone(auth.verify_session_token(token, now=1_000_000))

    def test_google_style_tokens_are_not_sessions(self):
        self.assertIsNone(auth.verify_session_token("eyJhbGciOiJSUzI1NiJ9.e30.c2ln"))
        self.assertIsNone(auth.verify_session_token("not-a-token"))

    def test_no_key_means_no_sessions(self):
        with mock.patch.object(auth, "SESSION_SECRET", ""), mock.patch.object(auth, "PRICE_IMPORT_SECRET", ""):
            self.assertIsNone(auth.issue_session_token({"email": "a@example.com"}))


if __name__ == "__main__":
    unittest.main()


class SessionMiddlewareTests(unittest.TestCase):
    """The auth middleware accepts a session token, and the allowed-email
    lists still apply to it."""

    def setUp(self):
        for name, value in {
            "SESSION_SECRET": "test-secret",
            "GOOGLE_AUTH_ENABLED": True,
            "GOOGLE_CLIENT_ID": "client",
            "AUTHORIZED_USER_EMAILS": {"a@example.com"},
            "ALLOWED_USER_EMAILS": {"a@example.com"},
        }.items():
            patcher = mock.patch.object(auth, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, token, path="/api/auth/me"):
        import asyncio

        from starlette.requests import Request
        from starlette.responses import PlainTextResponse

        request = Request({"type": "http", "method": "GET", "path": path, "headers": [(b"authorization", f"Bearer {token}".encode())], "query_string": b""})
        seen = {}

        async def call_next(req):
            seen["user"] = getattr(req.state, "user", None)
            return PlainTextResponse("ok")

        response = asyncio.run(auth.require_google_auth(request, call_next))
        return response.status_code, seen.get("user")

    def test_session_token_signs_in(self):
        token = auth.issue_session_token({"email": "a@example.com", "name": "A"})["token"]
        status, user = self.call(token)
        self.assertEqual(status, 200)
        self.assertEqual((user["email"], user["role"]), ("a@example.com", "full"))

    def test_removed_email_is_signed_out(self):
        token = auth.issue_session_token({"email": "gone@example.com"})["token"]
        self.assertEqual(self.call(token)[0], 403)

    def test_forged_token_rejected(self):
        self.assertEqual(self.call("a.b.c")[0], 401)
