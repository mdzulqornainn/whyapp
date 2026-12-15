import json
import unittest
from types import SimpleNamespace

from aiohttp.test_utils import make_mocked_request

import app


class EmptyCursor:
    def __init__(self):
        self.query = ""
        self.executions = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    async def execute(self, query, parameters=None):
        self.query = query
        self.executions.append((query, parameters))

    async def fetchone(self):
        return None


class EmptyConnection:
    def __init__(self, cursor):
        self.test_cursor = cursor

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    def cursor(self, *args, **kwargs):
        return self.test_cursor


class EmptyPool:
    def __init__(self):
        self.test_cursor = EmptyCursor()

    def acquire(self):
        return EmptyConnection(self.test_cursor)


class AuthenticationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app.web_app[app.DB_POOL_KEY] = EmptyPool()

    async def test_invalid_or_expired_session_is_not_authenticated(self):
        request = make_mocked_request(
            "GET",
            "/api/me",
            headers={"Cookie": f"{app.SESSION_COOKIE}=invalid-token"},
        )

        response = await app.current_user(request)

        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.text), {"authenticated": False})
        self.assertIn(
            "expires_at > UTC_TIMESTAMP()",
            app.web_app[app.DB_POOL_KEY].test_cursor.query,
        )

    async def test_https_session_cookie_is_secure_and_database_stores_only_hash(self):
        response = app.web.json_response({"status": "ok"})
        await app.set_session(
            response,
            SimpleNamespace(secure=True),
            {"user_id": "test-user", "username": "alice"},
        )

        session_cookie = response.cookies[app.SESSION_COOKIE]
        inserted_token_hash = app.web_app[app.DB_POOL_KEY].test_cursor.executions[-1][1][0]

        self.assertTrue(session_cookie["secure"])
        self.assertTrue(session_cookie["httponly"])
        self.assertEqual(session_cookie["samesite"], "Lax")
        self.assertNotEqual(session_cookie.value, inserted_token_hash)

    async def test_room_and_turn_config_require_authentication(self):
        room_response = await app.create_room(make_mocked_request("POST", "/api/rooms"))
        turn_response = await app.ice_configuration(
            make_mocked_request("GET", "/api/ice-config")
        )
        password_response = await app.verify_account_password(
            make_mocked_request("POST", "/api/verify-password")
        )

        self.assertEqual(room_response.status, 401)
        self.assertEqual(turn_response.status, 401)
        self.assertEqual(password_response.status, 401)

    async def test_cors_allows_configured_origin_and_rejects_unknown_origin(self):
        async def handler(request):
            return app.web.json_response({"status": "ok"})

        allowed_origin = next(iter(app.ALLOWED_ORIGINS))
        allowed_request = make_mocked_request(
            "GET",
            "/health",
            headers={"Origin": allowed_origin},
        )
        allowed_response = await app.cors_middleware(allowed_request, handler)

        rejected_request = make_mocked_request(
            "GET",
            "/health",
            headers={"Origin": "https://not-allowed.example"},
        )
        rejected_response = await app.cors_middleware(rejected_request, handler)

        self.assertEqual(
            allowed_response.headers["Access-Control-Allow-Origin"],
            allowed_origin,
        )
        self.assertEqual(rejected_response.status, 403)

    async def test_authentication_rate_limits_return_retry_after(self):
        request = SimpleNamespace(remote="192.0.2.99")
        app.RATE_LIMITS.clear()

        for action in ("login", "register", "verify_password"):
            for _ in range(app.AUTH_LIMITS[action]):
                self.assertIsNone(app.rate_limit_response(request, action))

            response = app.rate_limit_response(request, action)

            self.assertEqual(response.status, 429)
            self.assertGreater(int(response.headers["Retry-After"]), 0)


if __name__ == "__main__":
    unittest.main()
