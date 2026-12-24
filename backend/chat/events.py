"""
Small "something changed, please refresh" pushes to a user's presence socket.

The DATABASE is always the source of truth. These events only tell the browser
to re-fetch sooner, so they are best-effort: if Redis hiccups, the HTTP request
that triggered the event must still succeed, and the browser re-syncs when its
socket reconnects.
"""
import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

logger = logging.getLogger(__name__)

ROOMS_CHANGED = {"type": "rooms_changed"}        # chat list / unread counts / order changed
REQUESTS_CHANGED = {"type": "requests_changed"}  # incoming chat requests changed


def _send(user_id, message_type, data):
    async_to_sync(get_channel_layer().group_send)(
        f"presence_user_{user_id}",
        {"type": message_type, "data": data},
    )


def notify_user(user_id, payload):
    """Push `payload` to every open browser tab of this user. Never raises."""
    try:
        _send(user_id, "user_event", payload)
    except Exception:
        logger.warning(
            "Could not push %s to user %s", payload.get("type"), user_id, exc_info=True
        )


def notify_after_commit(user_id, payload):
    """
    Like notify_user, but waits until the database transaction is committed, so
    the browser never refreshes and finds the old data. Outside a transaction it
    runs immediately.
    """
    transaction.on_commit(lambda: notify_user(user_id, payload))


def announce_new_contacts(user_a_id, user_b_id):
    """
    Two people just became contacts (a chat request was accepted): both
    sidebars must show the new chat, and each must learn whether the other is
    online right now (presence is otherwise only sent when someone connects).
    """
    from .consumer import is_user_online  # local import: consumer imports models

    for me, other in ((user_a_id, user_b_id), (user_b_id, user_a_id)):
        notify_user(me, ROOMS_CHANGED)

        try:
            status = "online" if is_user_online(other) else "offline"
            _send(me, "presence_update", {"user_id": other, "status": status})
        except Exception:
            logger.warning("Could not send presence for user %s", other, exc_info=True)
