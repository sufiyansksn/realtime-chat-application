from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


class PasswordResetOTP(models.Model):
    """
    One row per "forgot password" request.

    - The 6-digit OTP is never stored in plain text, only a hash.
    - After the OTP is verified, a one-time reset token (also stored hashed) is
      issued. The final "set new password" step needs that token, so the OTP
      alone can never change a password.
    - Only the newest unused row is ever valid.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="password_reset_otps",
    )

    otp_hash = models.CharField(max_length=128)
    reset_token_hash = models.CharField(max_length=128, blank=True, default="")

    attempts = models.PositiveSmallIntegerField(default=0)
    is_used = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "-created_at"])]

    def __str__(self):
        return f"PasswordResetOTP(user={self.user_id}, used={self.is_used})"

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at

    @property
    def is_verified(self):
        return self.verified_at is not None

    @staticmethod
    def new_expiry():
        minutes = getattr(settings, "PASSWORD_RESET_OTP_MINUTES", 10)
        return timezone.now() + timedelta(minutes=minutes)
