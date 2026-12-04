
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import User
from .serializers import UserSearchSerializer
from chat.models import ChatRequest, Room, RoomMembership


class UserSearchView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = request.query_params.get("username", "").strip()

        # Require 2+ characters so nobody can dump the user list with an
        # empty search.
        if len(query) < 2:
            return Response([])

        users = User.objects.filter(
            username__icontains=query,
            is_active=True,
        ).exclude(
            id=request.user.id
        )[:10]

        results = []

        for user in users:
            room_name = (
                f"private_{min(request.user.id, user.id)}_"
                f"{max(request.user.id, user.id)}"
            )

            accepted_chat = Room.objects.filter(
                name=room_name,
                roommembership__user=request.user,
            ).filter(
                roommembership__user=user,
            ).exists()

            outgoing_request = ChatRequest.objects.filter(
                sender=request.user,
                receiver=user,
                status="PENDING",
            ).exists()

            incoming_request = ChatRequest.objects.filter(
                sender=user,
                receiver=request.user,
                status="PENDING",
            ).exists()

            if accepted_chat:
                relationship_status = "ACCEPTED"
            elif incoming_request:
                relationship_status = "PENDING_RECEIVED"
            elif outgoing_request:
                relationship_status = "PENDING_SENT"
            else:
                relationship_status = "NONE"

            user_data = UserSearchSerializer(user).data
            user_data["relationship_status"] = relationship_status
            results.append(user_data)

        return Response(results)
