import re
from datetime import timedelta
from unittest import mock

from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.urls import path
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from users.models import User

from . import password_reset
from .middleware import JWTAuthMiddleware
from .models import PasswordResetOTP

PASSWORD = "OldPass#12345"
STRONG = "Xk9#vTq2!zLm"


class AuthApiTests(APITestCase):
    """Task 2: login, register, refresh, logout."""

    def setUp(self):
        cache.clear()  # rate-limit counters live in the cache
        self.user = User.objects.create_user(
            username="sufiyan", email="sk@example.com", password=PASSWORD
        )

    def test_login_is_rate_limited(self):
        statuses = [self.login(password="wrong").status_code for _ in range(12)]
        self.assertEqual(statuses[:10], [400] * 10)
        self.assertEqual(statuses[10:], [429, 429])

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



# This is a Task 3: forgot password with email OTP

REQUEST = "/api/auth/password-reset/request/"
VERIFY = "/api/auth/password-reset/verify/"
CONFIRM = "/api/auth/password-reset/confirm/"


@override_settings(PASSWORD_RESET_SYNC_EMAIL=True)  # send inline so tests can read the mail
class PasswordResetTests(APITestCase):

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("sufiyan", "sk@example.com", PASSWORD)

    # ---- helpers ---
    def request_code(self, email="sk@example.com"):
        return self.client.post(REQUEST, {"email": email}, format="json")

    def otp_from_mail(self):
        return re.search(r"code is: (\d{6})", mail.outbox[-1].body).group(1)

    def verify(self, otp, email="sk@example.com"):
        return self.client.post(VERIFY, {"email": email, "otp": otp}, format="json")

    def confirm(self, token, new="Xk9#vTq2!zLm", confirm=None, email="sk@example.com"):
        return self.client.post(CONFIRM, {
            "email": email, "reset_token": token,
            "new_password": new, "confirm_password": confirm or new,
        }, format="json")

    def get_token(self):
        self.request_code()
        return self.verify(self.otp_from_mail()).json()["reset_token"]

    def login(self, password):
        return self.client.post("/api/auth/login/", {"email": "sk@example.com", "password": password}, format="json")

    # --- the happy path ----
    def test_full_flow_changes_the_password(self):
        self.assertEqual(self.request_code().status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["sk@example.com"])

        verified = self.verify(self.otp_from_mail())
        self.assertEqual(verified.status_code, 200)

        done = self.confirm(verified.json()["reset_token"])
        self.assertEqual(done.status_code, 200, done.content)

        self.assertEqual(self.login(PASSWORD).status_code, 400)       # old password dead
        self.assertEqual(self.login("Xk9#vTq2!zLm").status_code, 200) # new password works

    def test_email_is_matched_case_insensitively(self):
        self.request_code(email="SK@Example.COM")
        self.assertEqual(len(mail.outbox), 1)

    # ---- storage ----
    def test_otp_and_token_are_stored_hashed(self):
        self.request_code()
        otp = self.otp_from_mail()
        record = PasswordResetOTP.objects.get()
        self.assertNotIn(otp, record.otp_hash)
        self.assertTrue(record.otp_hash.startswith("pbkdf2_"))

        token = self.verify(otp).json()["reset_token"]
        record.refresh_from_db()
        self.assertNotIn(token, record.reset_token_hash)

    def test_otp_is_six_digits(self):
        for _ in range(20):
            self.assertRegex(password_reset._generate_otp(), r"^\d{6}$")

    # ---- no email enumeration ---
    def test_unknown_email_looks_identical_and_sends_nothing(self):
        known = self.request_code()
        unknown = self.request_code(email="ghost@example.com")
        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(known.json(), unknown.json())
        self.assertEqual(len(mail.outbox), 1)  # only the real user got mail

    def test_inactive_user_gets_nothing(self):
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.request_code().status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_failed_email_sending_is_not_revealed(self):
        with mock.patch("authentication.password_reset.send_mail", side_effect=OSError("smtp down")):
            with self.assertLogs("authentication.password_reset", level="ERROR"):  # logged, not shown to the user
                response = self.request_code()
        self.assertEqual(response.status_code, 200)

    def test_wrong_inputs_give_the_same_generic_error(self):
        self.request_code()
        real = self.otp_from_mail()
        wrong = "000000" if real != "000000" else "111111"
        unknown_user = self.verify(wrong, email="ghost@example.com")
        wrong_code = self.verify(wrong)
        self.assertEqual(unknown_user.status_code, 400)
        self.assertEqual(unknown_user.json(), wrong_code.json())

    def test_email_is_sent_in_background_thread_by_default(self):
        with override_settings(PASSWORD_RESET_SYNC_EMAIL=False):
            with mock.patch("authentication.password_reset.threading.Thread") as thread:
                self.request_code()
        thread.assert_called_once()
        thread.return_value.start.assert_called_once()

    # --- cooldown + invalidation ----
    def test_resend_cooldown(self):
        self.request_code()
        self.request_code()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(PasswordResetOTP.objects.count(), 1)

    def test_new_code_invalidates_the_old_one(self):
        self.request_code()
        first = self.otp_from_mail()
        PasswordResetOTP.objects.update(created_at=timezone.now() - timedelta(minutes=2))  # past cooldown

        self.request_code()
        second = self.otp_from_mail()
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(PasswordResetOTP.objects.filter(is_used=False).count(), 1)

        if first != second:  # (1 in a million they match)
            self.assertEqual(self.verify(first).status_code, 400)
        self.assertEqual(self.verify(second).status_code, 200)

    # ---- attempt limit, expiry, reuse ---
    def test_five_wrong_attempts_lock_the_code(self):
        self.request_code()
        real = self.otp_from_mail()
        wrong = "000000" if real != "000000" else "111111"
        for _ in range(5):
            self.assertEqual(self.verify(wrong).status_code, 400)
        locked = self.verify(real)  # even the RIGHT code is refused now
        self.assertEqual(locked.status_code, 400)
        self.assertIn("Too many", locked.json()["detail"])

    def test_expired_code_is_rejected(self):
        self.request_code()
        otp = self.otp_from_mail()
        PasswordResetOTP.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.verify(otp).status_code, 400)

    def test_code_cannot_be_reused_after_success(self):
        token = self.get_token()
        otp_record = PasswordResetOTP.objects.get()
        self.assertEqual(self.confirm(token).status_code, 200)
        otp_record.refresh_from_db()
        self.assertTrue(otp_record.is_used)
        self.assertEqual(self.confirm(token, new="Another#Pass99").status_code, 400)

    def test_verified_window_restarts_so_user_has_time_to_type(self):
        self.request_code()
        otp = self.otp_from_mail()
        PasswordResetOTP.objects.update(expires_at=timezone.now() + timedelta(seconds=5))
        token = self.verify(otp).json()["reset_token"]
        record = PasswordResetOTP.objects.get()
        self.assertGreater(record.expires_at, timezone.now() + timedelta(minutes=9))
        self.assertEqual(self.confirm(token).status_code, 200)

    # ---- the password cannot be changed without verifying first ----
    def test_cannot_confirm_without_verifying(self):
        self.request_code()
        self.assertEqual(self.confirm("x" * 40).status_code, 400)
        self.assertEqual(self.login(PASSWORD).status_code, 200)  # unchanged

    def test_unverified_otp_is_not_a_reset_token(self):
        self.request_code()
        otp = self.otp_from_mail()
        self.assertEqual(self.confirm(otp).status_code, 400)

    def test_wrong_token_is_rejected_even_after_a_successful_verify(self):
        self.get_token()  # OTP verified, real token issued...
        response = self.confirm("this-is-not-the-real-token")  # ...but we send a different one
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.login(PASSWORD).status_code, 200)  # password unchanged

    def test_token_for_one_account_does_not_work_on_another(self):
        other = User.objects.create_user("other", "other@example.com", PASSWORD)
        token = self.get_token()  # sufiyan's token
        self.assertEqual(self.confirm(token, email="other@example.com").status_code, 400)
        other.refresh_from_db()
        self.assertTrue(other.check_password(PASSWORD))

    # ---- new password rules ----
    def test_weak_or_mismatched_password_rejected_but_token_still_usable(self):
        token = self.get_token()
        self.assertEqual(self.confirm(token, new="12345678").status_code, 400)
        self.assertEqual(self.confirm(token, new="Xk9#vTq2!zLm", confirm="different").status_code, 400)
        self.assertEqual(self.confirm(token).status_code, 200)

    def test_input_validation(self):
        self.assertEqual(self.client.post(REQUEST, {"email": "not-an-email"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(REQUEST, {}, format="json").status_code, 400)
        self.assertEqual(self.verify("12345").status_code, 400)
        self.assertEqual(self.verify("abcdef").status_code, 400)

    # ---- sessions ----
    def test_reset_signs_the_user_out_everywhere(self):
        refresh = self.login(PASSWORD).json()["refresh"]
        renewed = self.client.post("/api/auth/token/refresh/", {"refresh": refresh}, format="json")
        self.assertEqual(renewed.status_code, 200)
        refresh = renewed.json()["refresh"]  # a live refresh token, as a logged-in browser would hold

        self.confirm(self.get_token())

        dead = self.client.post("/api/auth/token/refresh/", {"refresh": refresh}, format="json")
        self.assertEqual(dead.status_code, 401)

    # ---- rate limits ----
    def test_request_endpoint_is_rate_limited(self):
        statuses = [self.request_code(email=f"u{i}@example.com").status_code for i in range(12)]
        self.assertEqual(statuses[:10], [200] * 10)
        self.assertEqual(statuses[10:], [429, 429])
