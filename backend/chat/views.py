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

from django.db.models import Max, Count, Q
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
        return (
            Room.objects
            .filter(roommembership__user=self.request.user)
            .annotate(
                last_message_at=Max("messages__created_at"),
                unread_count=Count(
                    "messages__receipts",
                    filter=Q(
                        messages__receipts__recipient=self.request.user,
                        messages__receipts__read_at__isnull=True,
                    ),
                    distinct=True,
                ),
            )
            .order_by("-last_message_at", "-created_at")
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

        return Response(
            serializer.data,
            status=status.HTTP_201_CREATED,
        )


class ChatRequestAcceptView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, request_id):
        chat_request = get_object_or_404(
            ChatRequest,
            id=request_id
        )

        if chat_request.receiver != request.user:
            return Response(
                {"detail": "You are not allowed to accept this chat request."},
                status=status.HTTP_403_FORBIDDEN
            )

        if chat_request.status != "PENDING":
            return Response(
                {"detail": "This chat request has been processed."},
                status = status.HTTP_400_BAD_REQUEST
            )

        user1_id = min(chat_request.sender.id, chat_request.receiver.id)
        user2_id = max(chat_request.sender.id, chat_request.receiver.id)
        room_name = f"private_{user1_id}_{user2_id}"

        room, created = Room.objects.get_or_create(
            name = room_name,
            defaults={
                "created_by":request.user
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
        chat_request = get_object_or_404(
            ChatRequest,
            id = request_id
        )

        if chat_request.receiver != request.user:
            return Response(
                {"detail":"You are not allowed to Decline this chat request"},
                status=status.HTTP_403_FORBIDDEN
            )

        if chat_request.status != "PENDING":
            return Response(
                {"detail": "This chat request has been Processed"},
                status.HTTP_400_BAD_REQUEST
            )

        chat_request.status = "DECLINED"
        chat_request.save()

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



