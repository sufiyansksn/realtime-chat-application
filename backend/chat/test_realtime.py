"""
real-time behaviour, tested with TWO users over real consumers.

Presence needs Redis, so a fake Redis is patched in. Your real Redis container
is never touched by these tests.
"""
import json
from unittest import mock

import fakeredis
from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from users.models import User

from . import consumer as consumer_module
from .models import Message, MessageReceipt, Room, RoomMembership
from .routing import websocket_urlpatterns

APP = URLRouter(websocket_urlpatterns)

# Tests talk over an in-memory channel layer, never your real Redis, so they
# cannot reach sockets of a dev server that happens to be running.
IN_MEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


def open_socket(path, user):
    communicator = WebsocketCommunicator(APP, path)
    communicator.scope["user"] = user
    return communicator


@override_settings(CHANNEL_LAYERS=IN_MEMORY_LAYER)
class RealtimeBase(TransactionTestCase):
    def setUp(self):
        fake = fakeredis.FakeRedis(decode_responses=True)
        patcher = mock.patch.object(consumer_module, "redis_client", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.alice = User.objects.create_user("alice", "alice@x.com", "Pw12345!xyz")
        self.bobby = User.objects.create_user("bobby", "bobby@x.com", "Pw12345!xyz")
        self.room = Room.objects.create(name="private_test", created_by=self.alice)
        RoomMembership.objects.create(room=self.room, user=self.alice)
        RoomMembership.objects.create(room=self.room, user=self.bobby)
        self.opened = []

    async def chat(self, user):
        comm = open_socket(f"/ws/chat/{self.room.id}/", user)
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        self.opened.append(comm)
        return comm

    async def presence(self, user):
        comm = open_socket("/ws/presence/", user)
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        self.opened.append(comm)
        return comm

    async def close_all(self):
        for comm in self.opened:
            await comm.disconnect()

    @staticmethod
    async def drain(comm, timeout=0.4):
        """Collect everything this socket receives until it goes quiet."""
        out = []
        while not await comm.receive_nothing(timeout=timeout):
            out.append(await comm.receive_json_from())
        return out

    @staticmethod
    def of_type(events, kind):
        return [e for e in events if e.get("type") == kind]

    @database_sync_to_async
    def receipt(self, user):
        return MessageReceipt.objects.get(recipient=user)


class MessageFlowTests(RealtimeBase):
    async def test_message_reaches_both_and_only_recipient_gets_a_receipt(self):
        a, b = await self.chat(self.alice), await self.chat(self.bobby)
        await a.send_json_to({"type": "chat_message", "content": "  hi bobby  "})

        for comm in (a, b):
            event = await comm.receive_json_from()
            self.assertEqual(event["content"], "hi bobby")  # trimmed
            self.assertEqual(event["sender"], self.alice.id)

        receipt = await self.receipt(self.bobby)
        self.assertIsNone(receipt.delivered_at)
        self.assertIsNone(receipt.read_at)
        count = await database_sync_to_async(MessageReceipt.objects.count)()
        self.assertEqual(count, 1)  # none for the sender
        await self.close_all()

    async def test_non_member_cannot_connect(self):
        eve = await database_sync_to_async(User.objects.create_user)("eve12", "e@x.com", "Pw12345!xyz")
        comm = open_socket(f"/ws/chat/{self.room.id}/", eve)
        connected, _ = await comm.connect()
        self.assertFalse(connected)

    async def test_delivered_ack_from_the_chat_socket(self):
        a, b = await self.chat(self.alice), await self.chat(self.bobby)
        await a.send_json_to({"type": "chat_message", "content": "x"})
        msg = await b.receive_json_from()
        await a.receive_json_from()

        await b.send_json_to({"type": "delivered", "message_id": msg["id"]})
        update = await a.receive_json_from()
        self.assertEqual(update["type"], "delivery_update")
        self.assertEqual(update["message_id"], msg["id"])
        self.assertIsNotNone((await self.receipt(self.bobby)).delivered_at)

        # a sender cannot "deliver" their own message
        await a.send_json_to({"type": "delivered", "message_id": msg["id"]})
        self.assertTrue(await a.receive_nothing(timeout=0.3))
        await self.close_all()


class ReadReceiptTests(RealtimeBase):
    async def test_mark_read_tells_the_sender_and_is_saved(self):
        a, b = await self.chat(self.alice), await self.chat(self.bobby)
        await a.send_json_to({"type": "chat_message", "content": "x"})
        await a.receive_json_from(); await b.receive_json_from()

        await b.send_json_to({"type": "mark_read"})
        update = await a.receive_json_from()
        self.assertEqual(update["type"], "read_update")
        self.assertEqual(update["reader_id"], self.bobby.id)

        receipt = await self.receipt(self.bobby)
        self.assertIsNotNone(receipt.read_at)
        self.assertIsNotNone(receipt.delivered_at)  # read implies delivered

        # nothing new to read -> no second broadcast
        await b.send_json_to({"type": "mark_read"})
        self.assertTrue(await a.receive_nothing(timeout=0.3))
        await self.close_all()

    async def test_sender_cannot_mark_their_own_messages_read(self):
        a, b = await self.chat(self.alice), await self.chat(self.bobby)
        await a.send_json_to({"type": "chat_message", "content": "x"})
        await a.receive_json_from(); await b.receive_json_from()

        await a.send_json_to({"type": "mark_read"})
        self.assertTrue(await b.receive_nothing(timeout=0.3))
        self.assertIsNone((await self.receipt(self.bobby)).read_at)
        await self.close_all()

    async def test_each_user_reads_only_their_own_receipts(self):
        # bobby sends, alice reads: alice's mark_read must not touch bobby's side
        a, b = await self.chat(self.alice), await self.chat(self.bobby)
        await b.send_json_to({"type": "chat_message", "content": "from bobby"})
        await a.receive_json_from(); await b.receive_json_from()
        await b.send_json_to({"type": "mark_read"})
        self.assertTrue(await a.receive_nothing(timeout=0.3))
        await a.send_json_to({"type": "mark_read"})
        update = await b.receive_json_from()
        self.assertEqual(update["reader_id"], self.alice.id)
        await self.close_all()

    async def test_opening_history_over_http_marks_read_and_notifies_sender(self):
        a = await self.chat(self.alice)
        await a.send_json_to({"type": "chat_message", "content": "x"})
        await a.receive_json_from()

        client = APIClient(); client.force_authenticate(self.bobby)
        response = await sync_to_async(client.get)(f"/api/chat/rooms/{self.room.id}/messages/")
        self.assertEqual(response.status_code, 200)

        events = await self.drain(a)
        self.assertEqual(len(self.of_type(events, "read_update")), 1)
        self.assertIsNotNone((await self.receipt(self.bobby)).read_at)
        await self.close_all()


class InstantDeliveryTests(RealtimeBase):
    async def test_online_recipient_gets_delivered_without_opening_the_chat(self):
        a = await self.chat(self.alice)            # alice has the room open
        p_bob = await self.presence(self.bobby)    # bobby is online, but NOT in this chat
        await self.drain(p_bob)

        await a.send_json_to({"type": "chat_message", "content": "hello"})
        events = await self.drain(a)

        msg = self.of_type(events, "chat_message")[0]
        ticks = self.of_type(events, "delivery_update")
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["message_id"], msg["id"])
        self.assertEqual(ticks[0]["recipient_id"], self.bobby.id)
        # the tick is never delivered BEFORE the message it refers to
        self.assertLess(events.index(msg), events.index(ticks[0]))

        bob_events = await self.drain(p_bob)
        self.assertEqual(len(self.of_type(bob_events, "chat_notification")), 1)
        self.assertIsNotNone((await self.receipt(self.bobby)).delivered_at)
        self.assertIsNone((await self.receipt(self.bobby)).read_at)  # delivered, not read
        await self.close_all()

    async def test_two_browser_tabs_still_produce_one_tick(self):
        a = await self.chat(self.alice)
        p1, p2 = await self.presence(self.bobby), await self.presence(self.bobby)
        await self.drain(p1); await self.drain(p2)

        await a.send_json_to({"type": "chat_message", "content": "hello"})
        events = await self.drain(a)
        self.assertEqual(len(self.of_type(events, "delivery_update")), 1)
        await self.close_all()

    async def test_offline_recipient_stays_undelivered_then_delivered_on_connect(self):
        a = await self.chat(self.alice)
        await a.send_json_to({"type": "chat_message", "content": "while you were out"})
        events = await self.drain(a)
        self.assertEqual(self.of_type(events, "delivery_update"), [])
        self.assertIsNone((await self.receipt(self.bobby)).delivered_at)

        await self.presence(self.bobby)            # bobby comes online
        events = await self.drain(a)
        self.assertEqual(len(self.of_type(events, "delivery_update")), 1)
        self.assertIsNotNone((await self.receipt(self.bobby)).delivered_at)
        await self.close_all()

    async def test_sender_is_not_marked_delivered_to_themselves(self):
        p_alice = await self.presence(self.alice)
        await self.drain(p_alice)
        a = await self.chat(self.alice)
        await a.send_json_to({"type": "chat_message", "content": "x"})
        await self.drain(a)
        self.assertEqual(self.of_type(await self.drain(p_alice), "chat_notification"), [])
        await self.close_all()


class MessageLimitTests(RealtimeBase):
    async def _assert_rejected(self, payload, code):
        a, b = await self.chat(self.alice), await self.chat(self.bobby)
        await a.send_to(text_data=payload if isinstance(payload, str) else json.dumps(payload))
        error = await a.receive_json_from()
        self.assertEqual(error["type"], "error")
        self.assertEqual(error["code"], code)
        self.assertTrue(await b.receive_nothing(timeout=0.3))  # recipient sees nothing
        count = await database_sync_to_async(Message.objects.count)()
        self.assertEqual(count, 0)                              # nothing saved
        await self.close_all()

    async def test_message_over_limit_is_rejected_with_an_error(self):
        await self._assert_rejected({"type": "chat_message", "content": "x" * 4001}, "message_too_long")

    async def test_message_at_the_limit_is_accepted(self):
        a = await self.chat(self.alice)
        await a.send_json_to({"type": "chat_message", "content": "x" * 4000})
        self.assertEqual(len((await a.receive_json_from())["content"]), 4000)
        await self.close_all()

    async def test_oversized_frame_is_rejected_without_parsing(self):
        await self._assert_rejected("x" * (20 * 1024), "message_too_long")

    async def test_non_text_content_is_rejected(self):
        await self._assert_rejected({"type": "chat_message", "content": ["a"]}, "invalid_message")
        # (a number, a dict, null) must not crash the consumer either
        a = await self.chat(self.alice)
        for bad in (123, {"a": 1}, None):
            await a.send_json_to({"type": "chat_message", "content": bad})
            self.assertEqual((await a.receive_json_from())["code"], "invalid_message")
        await a.send_json_to({"type": "chat_message", "content": "still alive"})
        self.assertEqual((await a.receive_json_from())["content"], "still alive")
        await self.close_all()

    async def test_junk_input_is_ignored_and_connection_survives(self):
        a = await self.chat(self.alice)
        for junk in ("not json", "[1,2,3]", '"string"', "null", '{"type": "nope"}', '{"type": "chat_message"}'):
            await a.send_to(text_data=junk)
        await a.send_json_to({"type": "chat_message", "content": "   "})
        await a.send_to(bytes_data=b"\x00\x01")
        await a.send_json_to({"type": "delivered", "message_id": True})
        await a.send_json_to({"type": "delivered", "message_id": "abc"})
        events = await self.drain(a)
        self.assertEqual([e["code"] for e in events if e.get("type") == "error"], ["invalid_message"])
        await a.send_json_to({"type": "chat_message", "content": "ok"})
        self.assertEqual((await a.receive_json_from())["content"], "ok")
        await self.close_all()


@override_settings(CHANNEL_LAYERS=IN_MEMORY_LAYER)
class SerializerStateTests(TransactionTestCase):
    def setUp(self):
        self.alice = User.objects.create_user("alice", "alice@x.com", "Pw12345!xyz")
        self.bobby = User.objects.create_user("bobby", "bobby@x.com", "Pw12345!xyz")
        self.room = Room.objects.create(name="private_s", created_by=self.alice)
        RoomMembership.objects.create(room=self.room, user=self.alice)
        RoomMembership.objects.create(room=self.room, user=self.bobby)
        self.url = f"/api/chat/rooms/{self.room.id}/messages/"
        self.ca = APIClient(); self.ca.force_authenticate(self.alice)
        self.cb = APIClient(); self.cb.force_authenticate(self.bobby)

    def send(self, n=1):
        for i in range(n):
            m = Message.objects.create(room=self.room, sender=self.alice, content=f"m{i}")
            MessageReceipt.objects.create(message=m, recipient=self.bobby)

    def test_sender_sees_sent_then_delivered_then_read(self):
        self.send()
        first = self.ca.get(self.url).json()[0]
        self.assertEqual((first["delivered"], first["read"]), (False, False))

        MessageReceipt.objects.update(delivered_at="2026-01-01T00:00:00Z")
        second = self.ca.get(self.url).json()[0]
        self.assertEqual((second["delivered"], second["read"]), (True, False))

        self.cb.get(self.url)  # bobby opens the chat
        third = self.ca.get(self.url).json()[0]
        self.assertEqual((third["delivered"], third["read"]), (True, True))

    def test_read_state_persists_after_refresh(self):
        self.send(3)
        self.cb.get(self.url)
        for _ in range(2):  # "refresh" twice
            states = [(m["delivered"], m["read"]) for m in self.ca.get(self.url).json()]
            self.assertEqual(states, [(True, True)] * 3)
        self.assertTrue(all(r.read_at for r in MessageReceipt.objects.all()))

    def test_history_costs_a_constant_number_of_queries(self):
        self.send(3)
        with self.assertNumQueries(6):
            self.ca.get(self.url)
        MessageReceipt.objects.all().delete(); Message.objects.all().delete()
        self.send(40)
        with self.assertNumQueries(6):  # same, not 40x more
            self.ca.get(self.url)

    def test_multi_recipient_read_needs_everyone(self):
        carol = User.objects.create_user("carol", "carol@x.com", "Pw12345!xyz")
        RoomMembership.objects.create(room=self.room, user=carol)
        m = Message.objects.create(room=self.room, sender=self.alice, content="group")
        MessageReceipt.objects.create(message=m, recipient=self.bobby)
        MessageReceipt.objects.create(message=m, recipient=carol)
        self.cb.get(self.url)  # only bobby has read it
        self.assertFalse(self.ca.get(self.url).json()[0]["read"])
        cc = APIClient(); cc.force_authenticate(carol); cc.get(self.url)
        self.assertTrue(self.ca.get(self.url).json()[0]["read"])
