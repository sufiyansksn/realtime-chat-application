from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.middleware import BaseMiddleware
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

# WebSocket close code the frontend treats as "your login is not valid".
AUTH_FAILED_CODE = 4001


@database_sync_to_async
def get_active_user(user_id):
    User = get_user_model()
    return User.objects.filter(id=user_id, is_active=True).first()


class JWTAuthMiddleware(BaseMiddleware):
    """
    Authenticates a WebSocket with ?token=<ACCESS token>.

    Only ACCESS tokens are accepted. (The old UntypedToken check also accepted
    the 7-day REFRESH token, which should never be sent over a URL.)
    """

    async def __call__(self, scope, receive, send):
        query_params = parse_qs(scope["query_string"].decode())
        token = query_params.get("token", [None])[0]

        user = None

        if token:
            try:
                validated = AccessToken(token)  # checks signature, expiry, type
                user = await get_active_user(validated["user_id"])
            except TokenError:
                user = None

        if user is None:
            # Rejects the handshake (browser sees HTTP 403 / close code 1006).
            await send({"type": "websocket.close", "code": AUTH_FAILED_CODE})
            return

        scope["user"] = user

        return await super().__call__(scope, receive, send)
