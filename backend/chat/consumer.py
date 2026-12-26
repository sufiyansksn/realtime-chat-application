

import redis
from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.generic.websocket import WebsocketConsumer

from .models import Room, RoomMembership, Message, MessageReceipt

import json
import time

from django.conf import settings
from django.utils import timezone

from .events import ROOMS_CHANGED, notify_user

# Message limits. Over-long text is refused and the sender is told why.
MAX_MESSAGE_LENGTH = getattr(settings, "CHAT_MAX_MESSAGE_LENGTH", 4000)
# Hard cap on the raw frame so a huge payload is never even parsed.
MAX_FRAME_BYTES = 16 * 1024


def _now():
    """Seconds on a clock that never goes backwards (a function so tests can fake it)."""
    return time.monotonic()


# Flood control, per connection: at most this many messages in this many seconds.
RATE_LIMIT_MESSAGES = getattr(settings, "CHAT_RATE_LIMIT_MESSAGES", 20)
RATE_LIMIT_SECONDS = getattr(settings, "CHAT_RATE_LIMIT_SECONDS", 10)

# Presence uses a sorted set so each connection expires if its browser disappears
# without sending a WebSocket disconnect event.
redis_client = redis.Redis.from_url(
    settings.REDIS_URL,  # from backend/.env (was hardcoded to 127.0.0.1)
    decode_responses=True,
)

PRESENCE_TTL_SECONDS = 60
ACTIVE_CONNECTIONS_KEY = "presence:active_connections"


def user_connections_key(user_id):
    return f"presence:user:{user_id}:connections"


def connection_member(user_id, channel_name):
    return f"{user_id}|{channel_name}"


def _remove_expired_connections():
    """Remove expired connections and return users who became offline."""
    now = time.time()
    expired = redis_client.zrangebyscore(
        ACTIVE_CONNECTIONS_KEY, "-inf", now
    )
    users_to_check = set()

    for member in expired:
        user_id_text, channel_name = member.split("|", 1)
        user_id = int(user_id_text)

        # Only remove this connection if it is still expired. A heartbeat may
        # have refreshed it after zrangebyscore returned it.
        score = redis_client.zscore(ACTIVE_CONNECTIONS_KEY, member)
        if score is None or score > now:
            continue

        redis_client.zrem(ACTIVE_CONNECTIONS_KEY, member)
        redis_client.zrem(user_connections_key(user_id), channel_name)
        users_to_check.add(user_id)

    offline_users = []
    for user_id in users_to_check:
        # Also prune expired entries from this user's sorted set.
        redis_client.zremrangebyscore(
            user_connections_key(user_id), "-inf", now
        )
        if redis_client.zcard(user_connections_key(user_id)) == 0:
            offline_users.append(user_id)

    return offline_users


def add_user_connection(user_id, channel_name):
    """Register/refresh one connection; return True on offline -> online."""
    _remove_expired_connections()
    key = user_connections_key(user_id)
    before = redis_client.zcard(key)
    expiry = time.time() + PRESENCE_TTL_SECONDS
    member = connection_member(user_id, channel_name)

    redis_client.zadd(key, {channel_name: expiry})
    redis_client.zadd(ACTIVE_CONNECTIONS_KEY, {member: expiry})
    return before == 0


def refresh_user_connection(user_id, channel_name):
    """Refresh the TTL from a heartbeat; return True if it restores online."""
    offline_users = _remove_expired_connections()
    key = user_connections_key(user_id)
    before = redis_client.zcard(key)
    expiry = time.time() + PRESENCE_TTL_SECONDS
    member = connection_member(user_id, channel_name)

    redis_client.zadd(key, {channel_name: expiry})
    redis_client.zadd(ACTIVE_CONNECTIONS_KEY, {member: expiry})
    return before == 0, offline_users


def remove_user_connection(user_id, channel_name):
    """Remove one connection and return users who became offline."""
    offline_users = set(_remove_expired_connections())
    key = user_connections_key(user_id)
    member = connection_member(user_id, channel_name)

    existed = redis_client.zrem(key, channel_name) > 0
    redis_client.zrem(ACTIVE_CONNECTIONS_KEY, member)

    if existed and redis_client.zcard(key) == 0:
        offline_users.add(user_id)

    return offline_users


def is_user_online(user_id):
    now = time.time()
    key = user_connections_key(user_id)
    redis_client.zremrangebyscore(key, "-inf", now)
    return redis_client.zcard(key) > 0


@database_sync_to_async
def get_accepted_contacts_ids(user_id):
    from .models import ChatRequest

    sent_requests = ChatRequest.objects.filter(
        sender_id=user_id,
        status="ACCEPTED",
    ).values_list("receiver_id", flat=True)

    received_requests = ChatRequest.objects.filter(
        receiver_id=user_id,
        status="ACCEPTED",
    ).values_list("sender_id", flat=True)

    return list(set(sent_requests) | set(received_requests))


@database_sync_to_async
def is_room_member(room_id, user):
    return RoomMembership.objects.filter(
        room_id=room_id,
        user=user,
    ).exists()


def mark_delivered(message_id, recipient):
    """
    Set delivered_at once. Returns (delivered_at, changed).
    `changed` is True only the first time, so callers broadcast one tick per
    message instead of one per open browser tab.
    """
    receipt = MessageReceipt.objects.filter(
        message_id=message_id,
        recipient=recipient,
    ).first()

    if receipt is None:
        return None, False

    if receipt.delivered_at is None:
        receipt.delivered_at = timezone.now()
        receipt.save(update_fields=["delivered_at"])
        return receipt.delivered_at, True

    return receipt.delivered_at, False


@database_sync_to_async
def make_message_delivered(message_id, recipient):
    delivered_at, _ = mark_delivered(message_id, recipient)
    return delivered_at


class ChatConsumer(WebsocketConsumer):
    def connect(self):
        self.room_id = self.scope["url_route"]["kwargs"]["room_id"]

        is_member = async_to_sync(is_room_member)(
            self.room_id,
            self.scope["user"],
        )
        if not is_member:
            self.close(code=4003)
            return

        self.room_group_name = f"room_{self.room_id}"
        async_to_sync(self.channel_layer.group_add)(
            self.room_group_name,
            self.channel_name,
        )
        self.accept()

    def disconnect(self, close_code):
        if hasattr(self, "room_group_name"):
            async_to_sync(self.channel_layer.group_discard)(
                self.room_group_name,
                self.channel_name,
            )

    def is_rate_limited(self):
        """Sliding window: True when this connection is sending too fast."""
        now = _now()
        recent = self.__dict__.setdefault("recent_sends", [])

        while recent and now - recent[0] > RATE_LIMIT_SECONDS:
            recent.pop(0)

        if len(recent) >= RATE_LIMIT_MESSAGES:
            return True

        recent.append(now)
        return False

    def send_error(self, code, detail):
        self.send(text_data=json.dumps({
            "type": "error",
            "code": code,
            "detail": detail,
        }))

    def receive(self, text_data=None, bytes_data=None):
        # Binary frames and non-text input are not part of the protocol.
        if not isinstance(text_data, str):
            return

        if len(text_data) > MAX_FRAME_BYTES:
            self.send_error("message_too_long", "That message is too large.")
            return

        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            return

        if not isinstance(data, dict):
            return

        message_type = data.get("type")

        if message_type == "delivered":
            message_id = data.get("message_id")

            if isinstance(message_id, int) and not isinstance(message_id, bool):
                self.handle_delivery_act(message_id)

            return

        # The user has this chat open and is looking at it.
        if message_type == "mark_read":
            self.handle_mark_read()
            return

        if message_type != "chat_message":
            return

        # Counted before anything is saved, so a flood of long or invalid
        # messages cannot be used to hammer the server either.
        if self.is_rate_limited():
            self.send_error(
                "rate_limited",
                "You are sending messages too fast. Please slow down.",
            )
            return

        content = data.get("content")

        if not isinstance(content, str):
            self.send_error("invalid_message", "Message must be text.")
            return

        content = content.strip()

        if not content:
            return

        if len(content) > MAX_MESSAGE_LENGTH:
            self.send_error(
                "message_too_long",
                f"Message is too long (maximum {MAX_MESSAGE_LENGTH} characters).",
            )
            return

        room = Room.objects.get(id=self.room_id)
        message = Message.objects.create(
            room=room,
            sender=self.scope["user"],
            content=content,
        )

        # Creating a delivery/read receipt for each recipient.
        recipient_memberships = list(
            RoomMembership.objects.filter(room=room).exclude(user=self.scope["user"])
        )

        for membership in recipient_memberships:
            MessageReceipt.objects.get_or_create(
                message=message,
                recipient=membership.user,
            )

        # The sender's other tabs/devices need to move this chat to the top.
        notify_user(self.scope["user"].id, ROOMS_CHANGED)

        # Broadcast the message to the room FIRST...
        async_to_sync(self.channel_layer.group_send)(
            self.room_group_name,
            {
                "type": "chat_message",
                "message": {
                    "type": "chat_message",
                    "id": message.id,
                    "sender": message.sender_id,
                    "content": message.content,
                    "created_at": message.created_at.isoformat(),
                },
            },
        )

        # ...then notify each recipient's presence socket. If they are online
        # that socket marks the message delivered, and the sender must already
        # have the message on screen when that tick arrives.
        for membership in recipient_memberships:
            async_to_sync(self.channel_layer.group_send)(
                f"presence_user_{membership.user_id}",
                {
                    "type": "chat_notification",
                    "data": {
                        "type": "chat_notification",
                        "room_id": room.id,
                        "message_id": message.id,
                        "sender_id": self.scope["user"].id,
                    },
                },
            )

    def handle_mark_read(self):
        """Mark everything the other person sent as read, and tell them."""
        now = timezone.now()
        user = self.scope["user"]

        unread = MessageReceipt.objects.filter(
            message__room_id=self.room_id,
            recipient=user,
            read_at__isnull=True,
        )

        # Anything that is read has also been delivered.
        MessageReceipt.objects.filter(
            message__room_id=self.room_id,
            recipient=user,
            delivered_at__isnull=True,
        ).update(delivered_at=now)

        if not unread.update(read_at=now):
            return  # nothing new, so no broadcast

        # Their unread badge must clear in every tab/device.
        notify_user(user.id, ROOMS_CHANGED)

        async_to_sync(self.channel_layer.group_send)(
            self.room_group_name,
            {
                "type": "read_update",
                "data": {
                    "type": "read_update",
                    "reader_id": user.id,
                    "read_at": now.isoformat(),
                },
            },
        )

    def handle_delivery_act(self, message_id):
        message = Message.objects.filter(
            id = message_id,
            room_id=self.room_id,
        ).first()

        if message is None or message.sender_id == self.scope["user"].id:
            return

        deliverd_at = async_to_sync(make_message_delivered)(message_id, self.scope["user"],)

        if deliverd_at is None:
            return

        async_to_sync(self.channel_layer.group_send)(
            self.room_group_name,
            {
                "type": "delivery_update",
                "data": {
                    "type": "delivery_update",
                    "message_id": message_id,
                    "recipient_id" : self.scope["user"].id,
                    "delivered_at" : deliverd_at.isoformat(),
                }
            }
        )


    def chat_message(self, event):
        self.send(text_data=json.dumps(event["message"]))


    def delivery_update(self, event):
        self.send(text_data=json.dumps(event["data"]))

    def read_update(self, event):
        self.send(text_data=json.dumps(event["data"]))


class PresenceConsumer(WebsocketConsumer):
    def connect(self):
        self.user = self.scope["user"]
        if not self.user.is_authenticated:
            self.close(code=4003)
            return

        self.user_id = self.user.id
        self.connection_name = self.channel_name
        self.presence_group_name = f"presence_user_{self.user_id}"

        async_to_sync(self.channel_layer.group_add)(
            self.presence_group_name,
            self.channel_name,
        )
        self.accept()

        # Clear expired connections first, then register this socket.
        expired_offline_users = _remove_expired_connections()
        became_online = add_user_connection(self.user_id, self.connection_name)

        for offline_user_id in set(expired_offline_users):
            self.broadcast_presence_for_user(offline_user_id, "offline")

        if became_online:
            print("User became ONLINE:", self.user_id)
            self.broadcast_presence("online")

        # A newly connected client needs the current status of accepted contacts.
        self.send_initial_presence()

        # Anything sent to this user while they were offline is now delivered.
        self.deliver_pending()

        print(
            "Presence WebSocket connected:",
            self.user_id,
            "connection:",
            self.connection_name,
            "active connections:",
            redis_client.zcard(user_connections_key(self.user_id)),
        )

    def disconnect(self, close_code):
        print("Presence disconnect called:", close_code)

        if hasattr(self, "presence_group_name"):
            async_to_sync(self.channel_layer.group_discard)(
                self.presence_group_name,
                self.channel_name,
            )

        if hasattr(self, "user_id") and hasattr(self, "connection_name"):
            offline_users = remove_user_connection(
                self.user_id,
                self.connection_name,
            )
            for offline_user_id in offline_users:
                print("User became OFFLINE:", offline_user_id)
                self.broadcast_presence_for_user(offline_user_id, "offline")

            print(
                "Presence connection removed:",
                self.user_id,
                self.connection_name,
                "active connections:",
                redis_client.zcard(user_connections_key(self.user_id)),
            )

    def receive(self, text_data):
        """The frontend sends a heartbeat every 20 seconds."""
        try:
            data = json.loads(text_data)
        except (TypeError, json.JSONDecodeError):
            return

        if data.get("type") != "heartbeat":
            return

        became_online, expired_offline_users = refresh_user_connection(
            self.user_id,
            self.connection_name,
        )

        for offline_user_id in set(expired_offline_users):
            self.broadcast_presence_for_user(offline_user_id, "offline")

        if became_online:
            self.broadcast_presence("online")

    def presence_update(self, event):
        self.send(text_data=json.dumps(event["data"]))

    def user_event(self, event):
        """rooms_changed / requests_changed pushes (see chat/events.py)."""
        self.send(text_data=json.dumps(event["data"]))

    def chat_notification(self, event):
        data = event["data"]

        # This person has a live connection, so the message counts as
        # delivered now, without waiting for them to open the chat.
        message_id = data.get("message_id")

        if message_id is not None:
            delivered_at, changed = mark_delivered(message_id, self.user)

            if changed:
                self.notify_delivered(data["room_id"], message_id, delivered_at)

        self.send(text_data=json.dumps(data))

    def notify_delivered(self, room_id, message_id, delivered_at):
        async_to_sync(self.channel_layer.group_send)(
            f"room_{room_id}",
            {
                "type": "delivery_update",
                "data": {
                    "type": "delivery_update",
                    "message_id": message_id,
                    "recipient_id": self.user.id,
                    "delivered_at": delivered_at.isoformat(),
                },
            },
        )

    def deliver_pending(self):
        """
        Messages that arrived while this user was offline become delivered
        the moment they connect.
        """
        pending = list(
            MessageReceipt.objects.filter(
                recipient=self.user,
                delivered_at__isnull=True,
            ).select_related("message")[:500]
        )

        for receipt in pending:
            delivered_at, changed = mark_delivered(receipt.message_id, self.user)

            if changed:
                self.notify_delivered(
                    receipt.message.room_id, receipt.message_id, delivered_at
                )

    def broadcast_presence_for_user(self, user_id, status):
        contact_ids = async_to_sync(get_accepted_contacts_ids)(user_id)
        for contact_id in contact_ids:
            async_to_sync(self.channel_layer.group_send)(
                f"presence_user_{contact_id}",
                {
                    "type": "presence_update",
                    "data": {"user_id": user_id, "status": status},
                },
            )

    def broadcast_presence(self, status):
        self.broadcast_presence_for_user(self.user_id, status)

    def send_initial_presence(self):
        contact_ids = async_to_sync(get_accepted_contacts_ids)(self.user_id)
        for contact_id in contact_ids:
            status = "online" if is_user_online(contact_id) else "offline"
            self.send(text_data=json.dumps({
                "user_id": contact_id,
                "status": status,
            }))
