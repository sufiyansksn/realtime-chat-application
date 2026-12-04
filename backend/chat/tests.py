from rest_framework.test import APIClient, APITestCase

from users.models import User

from .models import ChatRequest, Message, MessageReceipt, Room, RoomMembership


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


class ChatSecurityTests(APITestCase):
    """Task 1: room/message access control and abuse limits."""

    def setUp(self):
        self.alice = User.objects.create_user("alice", "alice@x.com", "Pw12345!xyz")
        self.bobby = User.objects.create_user("bobby", "bobby@x.com", "Pw12345!xyz")
        self.mallory = User.objects.create_user("mallory", "mal@x.com", "Pw12345!xyz")

        self.alice_c = client_for(self.alice)
        self.bobby_c = client_for(self.bobby)
        self.mallory_c = client_for(self.mallory)

    def _connect_alice_and_bobby(self):
        request_id = self.alice_c.post(
            "/api/chat/request/", {"receiver": self.bobby.id}, format="json"
        ).json()["id"]
        response = self.bobby_c.post(f"/api/chat/request/{request_id}/accept/")
        self.assertEqual(response.status_code, 200)
        return Room.objects.get(id=response.json()["room_id"])

    # ---- the room-squatting attack that used to work ----
    def test_users_cannot_create_rooms(self):
        name = f"private_{min(self.alice.id, self.bobby.id)}_{max(self.alice.id, self.bobby.id)}"
        response = self.mallory_c.post("/api/chat/rooms/", {"name": name}, format="json")
        self.assertEqual(response.status_code, 405)
        self.assertFalse(Room.objects.filter(name=name).exists())

    def test_accepting_request_creates_room_with_exactly_two_members(self):
        room = self._connect_alice_and_bobby()
        members = set(RoomMembership.objects.filter(room=room).values_list("user_id", flat=True))
        self.assertEqual(members, {self.alice.id, self.bobby.id})

    def test_outsider_cannot_read_room_messages(self):
        room = self._connect_alice_and_bobby()
        Message.objects.create(room=room, sender=self.alice, content="secret")
        self.assertEqual(self.mallory_c.get(f"/api/chat/rooms/{room.id}/messages/").status_code, 403)

    def test_outsider_does_not_see_room_in_list(self):
        self._connect_alice_and_bobby()
        self.assertEqual(self.mallory_c.get("/api/chat/rooms/").json(), [])

    def test_unauthenticated_requests_rejected(self):
        anonymous = APIClient()
        for url in ("/api/chat/rooms/", "/api/chat/requests/", "/api/users/search/?username=al", "/api/auth/me/"):
            self.assertEqual(anonymous.get(url).status_code, 401, url)

    # ---- HTTP message POST is gone (no size limit, skipped receipts) ----
    def test_cannot_post_messages_over_http(self):
        room = self._connect_alice_and_bobby()
        response = self.alice_c.post(
            f"/api/chat/rooms/{room.id}/messages/", {"content": "x" * 100000}, format="json"
        )
        self.assertEqual(response.status_code, 405)
        self.assertEqual(Message.objects.count(), 0)

    # ---- opening a chat with nothing undelivered used to crash (HTTP 500) ----
    def test_opening_empty_chat_does_not_crash(self):
        room = self._connect_alice_and_bobby()
        self.assertEqual(self.alice_c.get(f"/api/chat/rooms/{room.id}/messages/").status_code, 200)

    # ---- user search ----
    def test_search_requires_two_characters(self):
        self.assertEqual(self.alice_c.get("/api/users/search/?username=").json(), [])
        self.assertEqual(self.alice_c.get("/api/users/search/?username=b").json(), [])
        results = self.alice_c.get("/api/users/search/?username=bo").json()
        self.assertEqual([u["username"] for u in results], ["bobby"])

    def test_search_excludes_self_and_hides_email(self):
        self.assertEqual(self.alice_c.get("/api/users/search/?username=alice").json(), [])  # never find yourself
        result = self.alice_c.get("/api/users/search/?username=mal").json()[0]
        self.assertEqual(set(result.keys()), {"id", "username", "relationship_status"})

    # ---- chat request rules ----
    def test_only_receiver_can_accept_or_decline(self):
        request_id = self.alice_c.post("/api/chat/request/", {"receiver": self.bobby.id}, format="json").json()["id"]
        self.assertEqual(self.mallory_c.post(f"/api/chat/request/{request_id}/accept/").status_code, 403)
        self.assertEqual(self.alice_c.post(f"/api/chat/request/{request_id}/accept/").status_code, 403)
        self.assertEqual(self.mallory_c.post(f"/api/chat/request/{request_id}/decline/").status_code, 403)

    def test_declined_request_can_be_resent_then_accepted(self):
        request_id = self.alice_c.post("/api/chat/request/", {"receiver": self.bobby.id}, format="json").json()["id"]
        self.bobby_c.post(f"/api/chat/request/{request_id}/decline/")
        self.assertEqual(ChatRequest.objects.get(id=request_id).status, "DECLINED")

        resend = self.alice_c.post("/api/chat/request/", {"receiver": self.bobby.id}, format="json")
        self.assertEqual(resend.status_code, 200)
        self.assertEqual(self.bobby_c.post(f"/api/chat/request/{request_id}/accept/").status_code, 200)

    def test_cannot_request_self_or_duplicate(self):
        self.assertEqual(self.alice_c.post("/api/chat/request/", {"receiver": self.alice.id}, format="json").status_code, 400)
        self.alice_c.post("/api/chat/request/", {"receiver": self.bobby.id}, format="json")
        self.assertEqual(self.alice_c.post("/api/chat/request/", {"receiver": self.bobby.id}, format="json").status_code, 400)

    # ---- unread counts are per-user ----
    def test_unread_count_is_per_user(self):
        room = self._connect_alice_and_bobby()
        for text in ("one", "two"):
            message = Message.objects.create(room=room, sender=self.alice, content=text)
            MessageReceipt.objects.create(message=message, recipient=self.bobby)

        bobby_rooms = self.bobby_c.get("/api/chat/rooms/").json()
        alice_rooms = self.alice_c.get("/api/chat/rooms/").json()
        self.assertEqual(bobby_rooms[0]["unread_count"], 2)
        self.assertEqual(alice_rooms[0]["unread_count"], 0)  # own messages never count

        self.bobby_c.get(f"/api/chat/rooms/{room.id}/messages/")  # bobby opens the chat
        self.assertEqual(self.bobby_c.get("/api/chat/rooms/").json()[0]["unread_count"], 0)
