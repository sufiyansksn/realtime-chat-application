from rest_framework import serializers
from .models import Room, Message,RoomMembership, ChatRequest
from users.serializers import UserSearchSerializer


class RoomSerializer(serializers.ModelSerializer):

    other_user = serializers.SerializerMethodField()
    last_message_at = serializers.SerializerMethodField()
    unread_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Room
        fields = [
            "id",
            "name",
            "created_at",
            "other_user",
            "last_message_at",
            "unread_count",
        ]

    def get_other_user(self, room):
        current_user = self.context["request"].user

        membership = RoomMembership.objects.filter(
            room=room
        ).exclude(user=current_user).first()

        if not membership:
            return None

        user = membership.user

        return {
            "id": user.id,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "username": user.username,
        }

    def get_last_message_at(self, room):
        return room.messages.order_by("-created_at").values_list(
            "created_at", flat=True
        ).first()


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



