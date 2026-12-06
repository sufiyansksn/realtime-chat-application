from datetime import timedelta

from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.urls import path
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from users.models import User

from .middleware import JWTAuthMiddleware

PASSWORD = "OldPass#12345"
STRONG = "Xk9#vTq2!zLm"


class AuthApiTests(APITestCase):
    """Task 2: login, register, refresh, logout."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="sufiyan", email="sk@example.com", password=PASSWORD
        )

    def login(self, email="sk@example.com", password=PASSWORD):
        return self.client.post(
            "/api/auth/login/", {"email": email, "password": password}, format="json"
        )

    # ---- login ----
    def test_login_returns_access_and_refresh(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"access", "refresh"})

    def test_login_email_is_case_insensitive(self):
        self.assertEqual(self.login(email="SK@Example.COM").status_code, 200)

    def test_login_errors_do_not_reveal_whether_email_exists(self):
        unknown_email = self.login(email="nobody@example.com")
        wrong_password = self.login(password="wrong")
        self.assertEqual(unknown_email.status_code, 400)
        self.assertEqual(unknown_email.json(), wrong_password.json())

    def test_inactive_user_cannot_login(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.login().status_code, 400)

    # ---- register ----
    def _register(self, **overrides):
        data = {
            "first_name": "A", "last_name": "B", "username": "newuser",
            "email": "New@Example.com", "password": STRONG, "confirm_password": STRONG,
        }
        data.update(overrides)
        return self.client.post("/api/auth/register/", data, format="json")

    def test_register_ok_and_email_lowercased(self):
        response = self._register()
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(User.objects.filter(email="new@example.com").exists())
        self.assertNotIn("password", response.json())

    def test_register_rejects_weak_password(self):
        response = self._register(password="12345678", confirm_password="12345678")
        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.json())

    def test_register_rejects_mismatch_and_duplicates(self):
        self.assertEqual(self._register(confirm_password="different").status_code, 400)
        self.assertEqual(self._register(email="sk@example.com").status_code, 400)
        self.assertEqual(self._register(username="SUFIYAN").status_code, 400)

    # ---- /me ----
    def test_me_requires_login(self):
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)

    def test_me_with_access_token(self):
        access = self.login().json()["access"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(self.client.get("/api/auth/me/").json()["username"], "sufiyan")

    def test_refresh_token_cannot_be_used_as_access_token(self):
        refresh = self.login().json()["refresh"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh}")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)

    # ---- refresh + rotation ----
    def test_refresh_rotates_and_old_token_dies(self):
        first = self.login().json()
        response = self.client.post(
            "/api/auth/token/refresh/", {"refresh": first["refresh"]}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        second = response.json()
        self.assertIn("access", second)
        self.assertNotEqual(second["refresh"], first["refresh"])

        # the old refresh token is now blacklisted
        replay = self.client.post(
            "/api/auth/token/refresh/", {"refresh": first["refresh"]}, format="json"
        )
        self.assertEqual(replay.status_code, 401)

        # the new one still works
        again = self.client.post(
            "/api/auth/token/refresh/", {"refresh": second["refresh"]}, format="json"
        )
        self.assertEqual(again.status_code, 200)

    def test_refresh_rejects_garbage(self):
        response = self.client.post(
            "/api/auth/token/refresh/", {"refresh": "not-a-token"}, format="json"
        )
        self.assertEqual(response.status_code, 401)

    # ---- logout ----
    def test_logout_kills_refresh_token(self):
        refresh = self.login().json()["refresh"]
        self.assertEqual(
            self.client.post("/api/auth/logout/", {"refresh": refresh}, format="json").status_code, 205
        )
        dead = self.client.post("/api/auth/token/refresh/", {"refresh": refresh}, format="json")
        self.assertEqual(dead.status_code, 401)

    def test_logout_twice_or_with_junk_still_succeeds(self):
        refresh = self.login().json()["refresh"]
        for body in ({"refresh": refresh}, {"refresh": refresh}, {"refresh": "junk"}, {}):
            self.assertEqual(self.client.post("/api/auth/logout/", body, format="json").status_code, 205)


class WebSocketAuthTests(APITestCase):
    """The WebSocket middleware must accept ONLY a valid ACCESS token."""

    def setUp(self):
        self.user = User.objects.create_user("sufiyan", "sk@example.com", PASSWORD)

        # Tokens are made here (sync) because RefreshToken.for_user writes to the DB.
        self.access = str(AccessToken.for_user(self.user))
        self.refresh = str(RefreshToken.for_user(self.user))
        expired = AccessToken.for_user(self.user)
        expired.set_exp(lifetime=-timedelta(seconds=10))
        self.expired = str(expired)

        async def app(scope, receive, send):
            await receive()                      # websocket.connect
            await send({"type": "websocket.accept"})

        self.app = JWTAuthMiddleware(URLRouter([path("ws/test/", app)]))

    async def _connect(self, token):
        url = "/ws/test/" + (f"?token={token}" if token is not None else "")
        communicator = WebsocketCommunicator(self.app, url)
        connected, _ = await communicator.connect()
        if connected:
            await communicator.disconnect()
        return connected

    async def test_valid_access_token_connects(self):
        self.assertTrue(await self._connect(self.access))

    async def test_refresh_token_is_rejected(self):
        self.assertFalse(await self._connect(self.refresh))

    async def test_expired_token_is_rejected(self):
        self.assertFalse(await self._connect(self.expired))

    async def test_missing_and_garbage_tokens_are_rejected(self):
        self.assertFalse(await self._connect(None))
        self.assertFalse(await self._connect("garbage"))

    async def test_deleted_or_inactive_user_is_rejected(self):
        self.user.is_active = False
        await self.user.asave()
        self.assertFalse(await self._connect(self.access))

        await self.user.adelete()
        self.assertFalse(await self._connect(self.access))
