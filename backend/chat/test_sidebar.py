"""
Task 5: the sidebar's data (order, unread counts, previews) and the push events
that keep it live (new request, request accepted, new message, read).
"""
from datetime import timedelta
from unittest import mock

import fakeredis
from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from users.models import User

from . import consumer as consumer_module
from .models import ChatRequest, Message, MessageReceipt, Room, RoomMembership
from .routing import websocket_urlpatterns

APP = URLRouter(websocket_urlpatterns)
IN_MEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
PASSWORD = "Pw12345!xyz"


def make_room(a, b, created_ago=timedelta(0)):
    room = Room.objects.create(name=f"private_{min(a.id, b.id)}_{max(a.id, b.id)}", created_by=a)
    RoomMembership.objects.create(room=room, user=a)
    RoomMembership.objects.create(room=room, user=b)
    if created_ago:
        Room.objects.filter(id=room.id).update(created_at=timezone.now() - created_ago)
    return room


def say(room, sender, recipient, text, ago=timedelta(0), read=False):
    message = Message.objects.create(room=room, sender=sender, content=text)
    receipt = MessageReceipt.objects.create(
        message=message, recipient=recipient,
        delivered_at=timezone.now() if read else None,
        read_at=timezone.now() if read else None,
    )
    if ago:
        Message.objects.filter(id=message.id).update(created_at=timezone.now() - ago)
    return message


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


# ===========================================================================
# What GET /api/chat/rooms/ returns
# ===========================================================================
class RoomListTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user("alice", "alice@x.com", PASSWORD)
        self.bobby = User.objects.create_user("bobby", "bobby@x.com", PASSWORD)
        self.carol = User.objects.create_user("carol", "carol@x.com", PASSWORD)
        self.ca, self.cb = client_for(self.alice), client_for(self.bobby)

    def rooms(self, client=None):
        return (client or self.ca).get("/api/chat/rooms/").json()

    def names(self, client=None):
        return [r["other_user"]["username"] for r in self.rooms(client)]

    # ---- ordering ----
    def test_most_recently_active_chat_is_first(self):
        r_bob = make_room(self.alice, self.bobby)
        r_carol = make_room(self.alice, self.carol)
        say(r_bob, self.bobby, self.alice, "older", ago=timedelta(hours=2))
        say(r_carol, self.carol, self.alice, "newer", ago=timedelta(hours=1))
        self.assertEqual(self.names(), ["carol", "bobby"])

        say(r_bob, self.alice, self.bobby, "now")  # SENDING moves a chat to the top...
        self.assertEqual(self.names(), ["bobby", "carol"])
        say(r_carol, self.carol, self.alice, "now too")  # ...and so does RECEIVING
        self.assertEqual(self.names(), ["carol", "bobby"])

    def test_new_empty_chat_ranks_by_the_day_it_was_created(self):
        r_bob = make_room(self.alice, self.bobby)
        say(r_bob, self.bobby, self.alice, "an hour ago", ago=timedelta(hours=1))
        make_room(self.alice, self.carol, created_ago=timedelta(minutes=1))  # just accepted, nobody wrote yet
        self.assertEqual(self.names(), ["carol", "bobby"])

    def test_old_empty_chat_does_not_beat_an_active_one(self):
        # PostgreSQL sorts NULL first in DESC order. Without the Coalesce fix an old,
        # silent chat would stay on top of every active chat forever.
        make_room(self.alice, self.carol, created_ago=timedelta(days=30))
        r_bob = make_room(self.alice, self.bobby)
        say(r_bob, self.bobby, self.alice, "recent", ago=timedelta(minutes=5))
        self.assertEqual(self.names(), ["bobby", "carol"])

    def test_both_users_see_the_same_order(self):
        r1 = make_room(self.alice, self.bobby)
        say(r1, self.alice, self.bobby, "hi", ago=timedelta(hours=1))
        self.assertEqual(self.rooms(self.ca)[0]["last_message_at"], self.rooms(self.cb)[0]["last_message_at"])

    # ---- unread counts ----
    def test_unread_counts_are_per_user(self):
        r1 = make_room(self.alice, self.bobby)
        r2 = make_room(self.alice, self.carol)
        say(r1, self.alice, self.bobby, "1")
        say(r1, self.alice, self.bobby, "2")
        say(r2, self.carol, self.alice, "3")

        by_name = lambda client: {r["other_user"]["username"]: r["unread_count"] for r in self.rooms(client)}
        self.assertEqual(by_name(self.ca), {"bobby": 0, "carol": 1})   # own messages never count
        self.assertEqual(by_name(self.cb), {"alice": 2})
        self.assertEqual(by_name(self.cb), {"alice": 2})               # same after a "refresh"

    def test_read_messages_are_not_counted_and_opening_clears_the_badge(self):
        r1 = make_room(self.alice, self.bobby)
        say(r1, self.alice, self.bobby, "old", read=True)
        say(r1, self.alice, self.bobby, "new")
        self.assertEqual(self.rooms(self.cb)[0]["unread_count"], 1)
        self.cb.get(f"/api/chat/rooms/{r1.id}/messages/")  # bobby opens the chat
        self.assertEqual(self.rooms(self.cb)[0]["unread_count"], 0)

    def test_chat_with_no_messages(self):
        make_room(self.alice, self.bobby)
        room = self.rooms()[0]
        self.assertEqual((room["unread_count"], room["last_message"], room["last_message_at"], room["last_message_is_mine"]),
                         (0, None, None, False))

    # ---- preview ----
    def test_last_message_preview_and_whose_it_is(self):
        r1 = make_room(self.alice, self.bobby)
        say(r1, self.alice, self.bobby, "first", ago=timedelta(minutes=5))
        say(r1, self.bobby, self.alice, "the latest one")
        mine, theirs = self.rooms(self.ca)[0], self.rooms(self.cb)[0]
        self.assertEqual((mine["last_message"], mine["last_message_is_mine"]), ("the latest one", False))
        self.assertEqual((theirs["last_message"], theirs["last_message_is_mine"]), ("the latest one", True))

    def test_long_and_multiline_previews_are_shortened_to_one_line(self):
        r1 = make_room(self.alice, self.bobby)
        say(r1, self.bobby, self.alice, "x" * 500)
        preview = self.rooms()[0]["last_message"]
        self.assertEqual(len(preview), 60)
        self.assertTrue(preview.endswith("\u2026"))

        say(r1, self.bobby, self.alice, "line one\n\nline   two\tend")
        self.assertEqual(self.rooms()[0]["last_message"], "line one line two end")

    # ---- who sees what ----
    def test_other_user_is_always_the_other_person(self):
        make_room(self.alice, self.bobby)
        self.assertEqual(self.rooms(self.ca)[0]["other_user"]["username"], "bobby")
        self.assertEqual(self.rooms(self.cb)[0]["other_user"]["username"], "alice")
        self.assertEqual(set(self.rooms(self.ca)[0]["other_user"]), {"id", "first_name", "last_name", "username"})  # no email

    def test_a_third_user_sees_none_of_it(self):
        say(make_room(self.alice, self.bobby), self.alice, self.bobby, "secret")
        self.assertEqual(self.rooms(client_for(self.carol)), [])

    # ---- cost ----
    def test_listing_costs_the_same_number_of_queries_for_1_or_12_chats(self):
        def cost():
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.ca.get("/api/chat/rooms/").status_code, 200)
            return len(ctx)

        r1 = make_room(self.alice, self.bobby)
        say(r1, self.bobby, self.alice, "hello")
        one = cost()

        for i in range(11):
            other = User.objects.create_user(f"user{i:02d}", f"u{i}@x.com", PASSWORD)
            say(make_room(self.alice, other), other, self.alice, f"msg {i}")
        twelve = cost()

        self.assertEqual(len(self.rooms()), 12)
        self.assertEqual(one, twelve)
        self.assertLessEqual(twelve, 4)


# ===========================================================================
# Push events over the presence socket
# ===========================================================================
@override_settings(CHANNEL_LAYERS=IN_MEMORY_LAYER)
class PushEventTests(TransactionTestCase):
    def setUp(self):
        fake = fakeredis.FakeRedis(decode_responses=True)
        patcher = mock.patch.object(consumer_module, "redis_client", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.alice = User.objects.create_user("alice", "alice@x.com", PASSWORD)
        self.bobby = User.objects.create_user("bobby", "bobby@x.com", PASSWORD)
        self.ca, self.cb = client_for(self.alice), client_for(self.bobby)
        self.opened = []

    async def presence(self, user):
        comm = WebsocketCommunicator(APP, "/ws/presence/")
        comm.scope["user"] = user
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        self.opened.append(comm)
        await self.drain(comm)  # throw away the initial presence messages
        return comm

    async def chat(self, user, room):
        comm = WebsocketCommunicator(APP, f"/ws/chat/{room.id}/")
        comm.scope["user"] = user
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        self.opened.append(comm)
        return comm

    async def close_all(self):
        for comm in self.opened:
            await comm.disconnect()

    @staticmethod
    async def drain(comm, timeout=0.4):
        out = []
        while not await comm.receive_nothing(timeout=timeout):
            out.append(await comm.receive_json_from())
        return out

    @staticmethod
    def types(events):
        return sorted(e["type"] if "type" in e else "presence_update" for e in events)

    async def post(self, client, url, data=None):
        return await sync_to_async(client.post)(url, data or {}, format="json")

    async def request_chat(self, sender_client, receiver):
        response = await self.post(sender_client, "/api/chat/request/", {"receiver": receiver.id})
        self.assertIn(response.status_code, (200, 201), response.content)
        return response.json()["id"]

    # ---- chat requests ----
    async def test_new_request_notifies_only_the_receiver(self):
        a, b = await self.presence(self.alice), await self.presence(self.bobby)
        await self.request_chat(self.ca, self.bobby)
        self.assertEqual(self.types(await self.drain(b)), ["requests_changed"])
        self.assertEqual(await self.drain(a), [])
        await self.close_all()

    async def test_resending_a_declined_request_notifies_again(self):
        request_id = await self.request_chat(self.ca, self.bobby)
        await self.post(self.cb, f"/api/chat/request/{request_id}/decline/")
        b = await self.presence(self.bobby)
        await self.request_chat(self.ca, self.bobby)
        self.assertEqual(self.types(await self.drain(b)), ["requests_changed"])
        await self.close_all()

    async def test_accepting_tells_the_sender_live_and_shows_whether_the_new_contact_is_online(self):
        a, b = await self.presence(self.alice), await self.presence(self.bobby)
        request_id = await self.request_chat(self.ca, self.bobby)
        await self.drain(b)

        response = await self.post(self.cb, f"/api/chat/request/{request_id}/accept/")
        self.assertEqual(response.status_code, 200)

        alice_events = await self.drain(a)
        self.assertIn("rooms_changed", self.types(alice_events))                       # new chat appears for the SENDER
        self.assertIn({"user_id": self.bobby.id, "status": "online"}, alice_events)    # and Bobby shows as online
        bobby_events = await self.drain(b)
        self.assertEqual(self.types(bobby_events).count("rooms_changed"), 1)
        self.assertIn("requests_changed", self.types(bobby_events))                    # request panel updates in other tabs
        self.assertIn({"user_id": self.alice.id, "status": "online"}, bobby_events)
        await self.close_all()

    async def test_new_contact_who_is_offline_is_shown_as_offline(self):
        a = await self.presence(self.alice)
        request_id = await self.request_chat(self.ca, self.bobby)
        await self.post(self.cb, f"/api/chat/request/{request_id}/accept/")  # bobby has no socket open
        self.assertIn({"user_id": self.bobby.id, "status": "offline"}, await self.drain(a))
        await self.close_all()

    async def test_declining_updates_only_the_decliners_tabs_and_not_the_sender(self):
        a, b = await self.presence(self.alice), await self.presence(self.bobby)
        request_id = await self.request_chat(self.ca, self.bobby)
        await self.drain(b)
        await self.post(self.cb, f"/api/chat/request/{request_id}/decline/")
        self.assertEqual(self.types(await self.drain(b)), ["requests_changed"])
        self.assertEqual(await self.drain(a), [])
        await self.close_all()

    async def test_double_accept_is_refused_and_sends_no_second_event(self):
        a, b = await self.presence(self.alice), await self.presence(self.bobby)
        request_id = await self.request_chat(self.ca, self.bobby)
        await self.post(self.cb, f"/api/chat/request/{request_id}/accept/")
        await self.drain(a); await self.drain(b)

        again = await self.post(self.cb, f"/api/chat/request/{request_id}/accept/")
        self.assertEqual(again.status_code, 400)
        self.assertEqual(await self.drain(a), [])
        self.assertEqual(await self.drain(b), [])
        rooms = await database_sync_to_async(Room.objects.count)()
        self.assertEqual(rooms, 1)
        await self.close_all()

    async def test_nobody_else_can_trigger_events_by_touching_a_request(self):
        eve = await database_sync_to_async(User.objects.create_user)("eve12", "eve@x.com", PASSWORD)
        a = await self.presence(self.alice)
        request_id = await self.request_chat(self.ca, self.bobby)
        self.assertEqual((await self.post(client_for(eve), f"/api/chat/request/{request_id}/accept/")).status_code, 403)
        self.assertEqual((await self.post(self.ca, f"/api/chat/request/{request_id}/accept/")).status_code, 403)
        self.assertEqual(await self.drain(a), [])
        await self.close_all()

    # ---- messages and reading ----
    async def _connected_pair(self):
        request_id = await self.request_chat(self.ca, self.bobby)
        response = await self.post(self.cb, f"/api/chat/request/{request_id}/accept/")
        return await database_sync_to_async(Room.objects.get)(id=response.json()["room_id"])

    async def test_sending_moves_the_chat_up_in_the_senders_other_tabs_and_notifies_the_recipient(self):
        room = await self._connected_pair()
        alice_tab2, bobby_tab = await self.presence(self.alice), await self.presence(self.bobby)
        a_chat = await self.chat(self.alice, room)

        await a_chat.send_json_to({"type": "chat_message", "content": "hi"})
        await self.drain(a_chat)

        self.assertIn("rooms_changed", self.types(await self.drain(alice_tab2)))
        self.assertIn("chat_notification", self.types(await self.drain(bobby_tab)))
        await self.close_all()

    async def test_reading_clears_the_badge_in_all_of_the_readers_tabs_only(self):
        room = await self._connected_pair()
        a_presence = await self.presence(self.alice)
        b_tab1, b_tab2 = await self.presence(self.bobby), await self.presence(self.bobby)
        a_chat, b_chat = await self.chat(self.alice, room), await self.chat(self.bobby, room)

        await a_chat.send_json_to({"type": "chat_message", "content": "hi"})
        await self.drain(a_chat); await self.drain(b_chat)
        await self.drain(a_presence); await self.drain(b_tab1); await self.drain(b_tab2)

        await b_chat.send_json_to({"type": "mark_read"})
        await self.drain(a_chat); await self.drain(b_chat)

        self.assertEqual(self.types(await self.drain(b_tab1)), ["rooms_changed"])
        self.assertEqual(self.types(await self.drain(b_tab2)), ["rooms_changed"])
        self.assertEqual(await self.drain(a_presence), [])  # the SENDER's sidebar is not affected by someone reading

        await b_chat.send_json_to({"type": "mark_read"})   # nothing new to read -> no event at all
        self.assertEqual(await self.drain(b_tab1), [])
        await self.close_all()

    async def test_opening_history_over_http_also_clears_the_badge_everywhere(self):
        room = await self._connected_pair()
        a_chat = await self.chat(self.alice, room)
        await a_chat.send_json_to({"type": "chat_message", "content": "hi"})
        await self.drain(a_chat)
        b_tab = await self.presence(self.bobby)

        response = await sync_to_async(self.cb.get)(f"/api/chat/rooms/{room.id}/messages/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("rooms_changed", self.types(await self.drain(b_tab)))

        await sync_to_async(self.cb.get)(f"/api/chat/rooms/{room.id}/messages/")  # nothing unread now
        self.assertEqual(await self.drain(b_tab), [])
        await self.close_all()

    # ---- resilience ----
    async def test_a_broken_channel_layer_never_breaks_the_request(self):
        request_id = await self.request_chat(self.ca, self.bobby)

        def broken():
            raise ConnectionError("redis is down")

        with mock.patch("chat.events.get_channel_layer", side_effect=broken):
            with self.assertLogs("chat.events", level="WARNING"):
                response = await self.post(self.cb, f"/api/chat/request/{request_id}/accept/")

        self.assertEqual(response.status_code, 200)  # the data is saved even though the push failed
        status = await database_sync_to_async(lambda: ChatRequest.objects.get(id=request_id).status)()
        self.assertEqual(status, "ACCEPTED")
        await self.close_all()

    async def test_users_without_an_open_socket_cause_no_errors(self):
        request_id = await self.request_chat(self.ca, self.bobby)
        response = await self.post(self.cb, f"/api/chat/request/{request_id}/accept/")
        self.assertEqual(response.status_code, 200)
