from rest_framework import serializers
from .models import Room, Message,RoomMembership, ChatRequest
from users.serializers import UserSearchSerializer


class RoomSerializer(serializers.ModelSerializer):
    """
    Built for RoomListView, which annotates last_message_at, last_message_text,
    last_message_sender_id and unread_count and prefetches the memberships, so
    listing any number of rooms costs a fixed number of queries.
    """

    PREVIEW_LENGTH = 60

    other_user = serializers.SerializerMethodField()
    last_message_at = serializers.DateTimeField(read_only=True)
    last_message = serializers.SerializerMethodField()
    last_message_is_mine = serializers.SerializerMethodField()
    unread_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Room
        fields = [
            "id",
            "name",
            "created_at",
            "other_user",
            "last_message_at",
            "last_message",
            "last_message_is_mine",
            "unread_count",
        ]

    def get_other_user(self, room):
        current_user = self.context["request"].user

        # .all() uses the prefetched memberships: no query per room.
        for membership in room.roommembership_set.all():
            if membership.user_id != current_user.id:
                user = membership.user

                return {
                    "id": user.id,
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "username": user.username,
                }

        return None

    def get_last_message(self, room):
        text = getattr(room, "last_message_text", None)

        if not text:
            return None

        text = " ".join(text.split())  # one line, even for multi-line messages

        if len(text) > self.PREVIEW_LENGTH:
            return text[: self.PREVIEW_LENGTH - 1] + "\u2026"

        return text

    def get_last_message_is_mine(self, room):
        sender_id = getattr(room, "last_message_sender_id", None)

        return sender_id is not None and sender_id == self.context["request"].user.id


class MessageSerializer(serializers.ModelSerializer):
    delivered = serializers.SerializerMethodField()
    read = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = "__all__"
        read_only_fields = [
            "room",
            "sender",
        ]

    def _receipt_state(self, message, field):
        """
        True when the receipt(s) have `field` set.
        For a message we sent: every recipient must have it.
        For a message we received: our own receipt.
        Uses the prefetched receipts, so it costs no extra queries per message.
        """
        request = self.context.get("request")

        if request is None or not request.user.is_authenticated:
            return False

        receipts = list(message.receipts.all())

        if message.sender_id == request.user.id:
            return bool(receipts) and all(
                getattr(receipt, field) is not None for receipt in receipts
            )

        own = next(
            (r for r in receipts if r.recipient_id == request.user.id), None
        )

        return own is not None and getattr(own, field) is not None

    def get_delivered(self, message):
        return self._receipt_state(message, "delivered_at")

    def get_read(self, message):
        return self._receipt_state(message, "read_at")


class ChatRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChatRequest
        fields = ["id", "receiver", "status", "created_at"]
        read_only_fields = ["id", "status", "created_at"]

class IncomingChatRequestSerializer(serializers.ModelSerializer):
    sender = UserSearchSerializer(read_only=True)

    class Meta:
        model = ChatRequest
        fields = ["id", "sender", "status", "created_at"]



