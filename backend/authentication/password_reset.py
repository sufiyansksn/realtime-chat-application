"""
Business logic for "forgot password -> OTP by email -> set new password".

Kept out of views.py so the views stay thin and this is easy to test.
"""
import logging
import secrets
import threading
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from users.models import User

from .models import PasswordResetOTP

logger = logging.getLogger(__name__)

OTP_LENGTH = 6
GENERIC_ERROR = "Invalid or expired code."


def _setting(name, default):
    return getattr(settings, name, default)


class PasswordResetError(Exception):
    """Carries a message that is safe to show to the end user."""


def _generate_otp():
    # `secrets` (not `random`) -> cryptographically secure
    return "".join(secrets.choice("0123456789") for _ in range(OTP_LENGTH))


def _send_otp_email(email, name, otp):
    minutes = _setting("PASSWORD_RESET_OTP_MINUTES", 10)

    text = (
        f"Hi {name},\n\n"
        f"Your ChatSphere password reset code is: {otp}\n\n"
        f"It expires in {minutes} minutes. If you did not request this, you can "
        f"ignore this email and your password will not change.\n"
    )

    html = f"""
    <div style="font-family:Arial,sans-serif;max-width:480px;margin:auto;padding:24px;">
      <h2 style="margin:0 0 12px;">Reset your password</h2>
      <p>Hi {name}, use this code to reset your ChatSphere password:</p>
      <p style="font-size:32px;font-weight:700;letter-spacing:8px;margin:20px 0;">{otp}</p>
      <p style="color:#666;">This code expires in {minutes} minutes.
      If you did not request it, ignore this email.</p>
    </div>
    """

    try:
        send_mail(
            subject="Your ChatSphere password reset code",
            message=text,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            html_message=html,
            fail_silently=False,
        )
    except Exception:
        # Never tell the caller: a visible error would reveal that the account
        # exists. Check the server log instead.
        logger.exception("Could not send password reset email")


def _deliver(email, name, otp):
    """
    Send in a background thread. A real SMTP call takes 1-2 seconds, and only
    for registered emails, so sending inline would let anyone tell which
    emails are registered just by timing the response.
    """
    if _setting("PASSWORD_RESET_SYNC_EMAIL", False):  # tests
        _send_otp_email(email, name, otp)
        return

    threading.Thread(
        target=_send_otp_email, args=(email, name, otp), daemon=True
    ).start()


def request_otp(email):
    """
    Create and email a new OTP.

    Returns nothing and never raises for unknown emails or cooldown hits, so
    the API answers identically whether or not the account exists.
    """
    user = User.objects.filter(email__iexact=email.strip()).first()

    if user is None or not user.is_active:
        return

    latest = user.password_reset_otps.first()
    cooldown = _setting("PASSWORD_RESET_RESEND_SECONDS", 60)

    if latest is not None and (
        timezone.now() - latest.created_at < timedelta(seconds=cooldown)
    ):
        return

    otp = _generate_otp()

    with transaction.atomic():
        # Only the newest OTP may ever be valid.
        user.password_reset_otps.filter(is_used=False).update(is_used=True)

        PasswordResetOTP.objects.create(
            user=user,
            otp_hash=make_password(otp),
            expires_at=PasswordResetOTP.new_expiry(),
        )

    _deliver(user.email, user.first_name or user.username, otp)


def _active_record(email):
    user = User.objects.filter(email__iexact=email.strip()).first()

    if user is None:
        raise PasswordResetError(GENERIC_ERROR)

    record = user.password_reset_otps.filter(is_used=False).first()

    if record is None or record.is_expired:
        raise PasswordResetError(GENERIC_ERROR)

    return user, record


def verify_otp(email, otp):
    """Check the OTP. On success returns a one-time reset token."""
    _, record = _active_record(email)

    max_attempts = _setting("PASSWORD_RESET_MAX_ATTEMPTS", 5)

    if record.attempts >= max_attempts:
        record.is_used = True
        record.save(update_fields=["is_used"])
        raise PasswordResetError("Too many wrong attempts. Request a new code.")

    if not check_password(otp.strip(), record.otp_hash):
        record.attempts += 1
        record.save(update_fields=["attempts"])
        raise PasswordResetError(GENERIC_ERROR)

    reset_token = secrets.token_urlsafe(32)

    record.reset_token_hash = make_password(reset_token)
    record.verified_at = timezone.now()
    # Fresh window to type the new password (the OTP itself was spent on this).
    record.expires_at = PasswordResetOTP.new_expiry()
    record.save(update_fields=["reset_token_hash", "verified_at", "expires_at"])

    return reset_token


def reset_password(email, reset_token, new_password):
    """Set the new password. Needs the token returned by verify_otp()."""
    user, record = _active_record(email)

    if (
        not record.is_verified
        or not record.reset_token_hash
        or not check_password(reset_token, record.reset_token_hash)
    ):
        raise PasswordResetError(GENERIC_ERROR)

    with transaction.atomic():
        user.set_password(new_password)  # Django's password hashing
        user.save(update_fields=["password"])

        record.is_used = True  # a code/token can never be used twice
        record.save(update_fields=["is_used"])

    # Sign the user out everywhere: kill every refresh token they hold.
    _blacklist_all_tokens(user)


def _blacklist_all_tokens(user):
    from rest_framework_simplejwt.token_blacklist.models import (
        BlacklistedToken,
        OutstandingToken,
    )

    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)
