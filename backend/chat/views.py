from django.shortcuts import render, get_object_or_404
from rest_framework.generics import CreateAPIView, ListAPIView, ListCreateAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from .models import Room, RoomMembership, Message, ChatRequest, MessageReceipt
from .serializers import RoomSerializer, MessageSerializer, ChatRequestSerializer, IncomingChatRequestSerializer

from django.shortcuts import get_object_or_404

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.utils import timezone

from users.models import User

from django.db import transaction
from django.db.models import Count, F, Max, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Coalesce

from .events import (
    REQUESTS_CHANGED,
    ROOMS_CHANGED,
    announce_new_contacts,
    notify_after_commit,
    notify_user,
)
# Create your views here.


class RoomListView(ListAPIView):
    """
    Read-only. Rooms are created ONLY by accepting a chat request.
    (Letting users POST rooms allowed anyone to pre-create "private_X_Y" and
    be added to two other people's private chat.)
    """


    serializer_class = RoomSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user

        latest_message = Message.objects.filter(
            room=OuterRef("pk")
        ).order_by("-created_at", "-id")

        return (
            Room.objects
            .filter(roommembership__user=user)
            .annotate(
                last_message_at=Max("messages__created_at"),
                last_message_text=Subquery(latest_message.values("content")[:1]),
                last_message_sender_id=Subquery(latest_message.values("sender_id")[:1]),
                unread_count=Count(
                    "messages__receipts",
                    filter=Q(
                        messages__receipts__recipient=user,
                        messages__receipts__read_at__isnull=True,
                    ),
                    distinct=True,
                ),
                # Most recent activity: the last message, or the day the chat
                # started if nobody has written yet. (Ordering by last_message_at
                # alone puts chats WITHOUT messages first on PostgreSQL, because
                # PostgreSQL sorts NULL first in descending order.)
                activity_at=Coalesce(Max("messages__created_at"), F("created_at")),
            )
            .prefetch_related(
                Prefetch(
                    "roommembership_set",
                    queryset=RoomMembership.objects.select_related("user"),
                )
            )
            .order_by("-activity_at", "-id")
        )


class MessageListView(ListAPIView):
    """
    History only. Messages are sent over the WebSocket, which saves them,
    creates receipts and broadcasts. The old HTTP POST skipped all of that
    and had no size limit.
    """
    serializer_class = MessageSerializer
    permission_classes = [IsAuthenticated]

    def get_room(self):
        room = get_object_or_404(
            Room,
            id=self.kwargs["room_id"],
        )

        is_member = RoomMembership.objects.filter(
            room=room,
            user=self.request.user,
        ).exists()

        if not is_member:
            raise PermissionDenied(
                "You are not a member of this room."
            )

        return room

    def get_queryset(self):
        room = self.get_room()
        user = self.request.user

        # Acknowledge previously undelivered messages received by this user.
        pending_receipts = Message.objects.filter(
            room=room,
            receipts__recipient=user,
            receipts__delivered_at__isnull=True,
        ).exclude(
            sender=user,
        ).distinct()

        delivered_message_ids = list(
            pending_receipts.values_list("id", flat=True)
        )

        if delivered_message_ids:
            MessageReceipt.objects.filter(
                message_id__in=delivered_message_ids,
                recipient=user,
                delivered_at__isnull=True,
            ).update(delivered_at=timezone.now())

            # Notify connected users in this room about delivery updates.
            channel_layer = get_channel_layer()

            for message_id in delivered_message_ids:
                async_to_sync(channel_layer.group_send)(
                    f"room_{room.id}",
                    {
                        "type": "delivery_update",
                        "data": {
                            "type": "delivery_update",
                            "message_id": message_id,
                            "recipient_id": user.id,
                        },
                    },
                )

        # ?peek=1 loads the history WITHOUT marking anything read. The web app
        # uses it, and marks messages read itself (over the WebSocket) only
        # while the chat is actually on screen. Otherwise a reload in a hidden
        # browser tab would show the sender blue ticks nobody has earned.
        if self.request.query_params.get("peek") == "1":
            return Message.objects.filter(room=room).order_by(
                "created_at"
            ).prefetch_related("receipts")

        # Opening the conversation means the user has read what is in it.
        # Tell the sender straight away so they see the blue ticks.
        now = timezone.now()
        newly_read = MessageReceipt.objects.filter(
            message__room=room,
            recipient=user,
            read_at__isnull=True,
        ).exclude(
            message__sender=user,
        ).update(
            read_at=now
        )

        if newly_read:
            notify_user(user.id, ROOMS_CHANGED)  # their unread badge clears everywhere

            async_to_sync(get_channel_layer().group_send)(
                f"room_{room.id}",
                {
                    "type": "read_update",
                    "data": {
                        "type": "read_update",
                        "reader_id": user.id,
                        "read_at": now.isoformat(),
                    },
                },
            )

        return Message.objects.filter(room=room).order_by(
            "created_at"
        ).prefetch_related("receipts")


class ChatRequestCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        receiver_id = request.data.get("receiver")

        if not receiver_id:
            return Response(
                {"detail": "Receiver is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            receiver = User.objects.get(id=receiver_id)
        except (User.DoesNotExist, ValueError, TypeError):
            return Response(
                {"detail": "Invalid receiver."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if receiver.id == request.user.id:
            return Response(
                {"detail": "You cannot send a request to yourself."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Check whether the users are already connected.
        user1_id = min(request.user.id, receiver.id)
        user2_id = max(request.user.id, receiver.id)
        room_name = f"private_{user1_id}_{user2_id}"

        accepted_chat = Room.objects.filter(
            name=room_name,
            roommembership__user=request.user,
        ).filter(
            roommembership__user=receiver,
        ).exists()

        if accepted_chat:
            return Response(
                {"detail": "You are already connected to this user."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Find an existing request regardless of its status.
        existing_request = ChatRequest.objects.filter(
            sender=request.user,
            receiver=receiver,
        ).first()

        if existing_request:
            if existing_request.status == "PENDING":
                return Response(
                    {"detail": "A request is already pending."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if existing_request.status == "ACCEPTED":
                return Response(
                    {"detail": "This request was already accepted."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # A previously declined request can be sent again.
            existing_request.status = "PENDING"
            existing_request.save(update_fields=["status"])

            notify_after_commit(receiver.id, REQUESTS_CHANGED)

            return Response(
                {
                    "id": existing_request.id,
                    "receiver": receiver.id,
                    "status": existing_request.status,
                },
                status=status.HTTP_200_OK,
            )

        # Check whether the other user has already requested you.
        reverse_request = ChatRequest.objects.filter(
            sender=receiver,
            receiver=request.user,
            status="PENDING",
        ).first()

        if reverse_request:
            return Response(
                {
                    "detail": (
                        "This user has already sent you a request. "
                        "Check your incoming requests."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ChatRequestSerializer(
            data={"receiver": receiver.id}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save(sender=request.user)

        notify_after_commit(receiver.id, REQUESTS_CHANGED)

        return Response(
            serializer.data,
            status=status.HTTP_201_CREATED,
        )


class ChatRequestAcceptView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, request_id):
        # One transaction with the request row locked: a double click, or two
        # tabs, cannot accept the same request twice.
        with transaction.atomic():
            chat_request = get_object_or_404(
                ChatRequest.objects.select_for_update().select_related("sender", "receiver"),
                id=request_id,
            )

            if chat_request.receiver != request.user:
                return Response(
                    {"detail": "You are not allowed to accept this chat request."},
                    status=status.HTTP_403_FORBIDDEN
                )

            if chat_request.status != "PENDING":
                return Response(
                    {"detail": "This chat request has been processed."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            user1_id = min(chat_request.sender.id, chat_request.receiver.id)
            user2_id = max(chat_request.sender.id, chat_request.receiver.id)
            room_name = f"private_{user1_id}_{user2_id}"

            room, created = Room.objects.get_or_create(
                name=room_name,
                defaults={
                    "created_by": request.user
                }
            )

            RoomMembership.objects.get_or_create(
                room=room,
                user=chat_request.sender
            )

            RoomMembership.objects.get_or_create(
                room=room,
                user=chat_request.receiver
            )

            chat_request.status = "ACCEPTED"
            chat_request.save()

            sender_id = chat_request.sender_id
            receiver_id = chat_request.receiver_id

            # Pushed only after the transaction commits, so the browsers that
            # refresh because of it always find the new room.
            transaction.on_commit(lambda: announce_new_contacts(sender_id, receiver_id))
            notify_after_commit(receiver_id, REQUESTS_CHANGED)  # their other tabs

        return Response(
            {
                "detail": "Chat request accepted.",
                "request_id": chat_request.id,
                "status": chat_request.status,
                "room_id": room.id,
            },
            status=status.HTTP_200_OK
        )

class ChatRequestDeclineView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, request_id):
        with transaction.atomic():
            chat_request = get_object_or_404(
                ChatRequest.objects.select_for_update(),
                id=request_id,
            )

            if chat_request.receiver != request.user:
                return Response(
                    {"detail": "You are not allowed to Decline this chat request"},
                    status=status.HTTP_403_FORBIDDEN
                )

            if chat_request.status != "PENDING":
                return Response(
                    {"detail": "This chat request has been Processed"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            chat_request.status = "DECLINED"
            chat_request.save()

            # Only the decliner's own tabs are told. The sender is deliberately
            # NOT notified of a decline; they simply keep seeing "Request Sent".
            notify_after_commit(chat_request.receiver_id, REQUESTS_CHANGED)

        return Response(
            {
                "detail": "Chat request declined.",
                "request_id": chat_request.id,
                "status": chat_request.status,
            },
            status=status.HTTP_200_OK
        )

class ChatRequestListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        requests = ChatRequest.objects.filter(
            receiver = request.user,
            status = "PENDING"
        )

        serializer = IncomingChatRequestSerializer(
            requests,
            many=True
        )

        return Response (serializer.data)



# class RoomCreateView(CreateAPIView):

#     queryset = Room.objects.all()

#     serializer_class = RoomSerializer

#     permission_class = [IsAuthenticated]

#     def perform_create(self, serializer):
#         room = serializer.save(created_by=self.request.user)

#         RoomMembership.objects.create(
#             room=room,
#             user=self.request.user
#         )


# class RoomListView(ListAPIView):

#     serializer_class = RoomSerializer

#     permission_classes = [IsAuthenticated]

#     def get_queryset(self):
#         return Room.objects.filter(
#             roommembership__user=self.request.user
#         )



