"""
Task 6: flood control on the chat socket, and loading history without marking it read.
"""
from unittest import mock

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from rest_framework.test import APIClient

from . import consumer as consumer_module
from .models import Message, MessageReceipt
from .test_realtime import RealtimeBase


class FloodControlTests(RealtimeBase):
    """RealtimeBase gives us two users (alice, bobby) in one room, and fake Redis."""

    def limit(self, count, seconds=10):
        for name, value in (("RATE_LIMIT_MESSAGES", count), ("RATE_LIMIT_SECONDS", seconds)):
            patcher = mock.patch.object(consumer_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def say(text):
        return {"type": "chat_message", "content": text}

    async def test_a_fast_sender_is_told_to_slow_down_and_the_extra_message_is_not_saved(self):
        self.limit(3)
        a, b = await self.chat(self.alice), await self.chat(self.bobby)

        for i in range(3):
            await a.send_json_to(self.say(f"m{i}"))
        await a.send_json_to(self.say("one too many"))

        events = await self.drain(a)
        self.assertEqual([e["content"] for e in self.of_type(events, "chat_message")], ["m0", "m1", "m2"])
        error = self.of_type(events, "error")[0]
        self.assertEqual(error["code"], "rate_limited")

        received = [e["content"] for e in self.of_type(await self.drain(b), "chat_message")]
        self.assertNotIn("one too many", received)
        saved = await database_sync_to_async(lambda: list(Message.objects.values_list("content", flat=True)))()
        self.assertEqual(saved, ["m0", "m1", "m2"])
        await self.close_all()

    async def test_the_limit_applies_per_connection_not_to_everybody(self):
        self.limit(2)
        a, b = await self.chat(self.alice), await self.chat(self.bobby)
        for i in range(3):
            await a.send_json_to(self.say(f"a{i}"))
        await b.send_json_to(self.say("bobby is fine"))
        events = await self.drain(b)
        self.assertEqual([e["content"] for e in self.of_type(events, "chat_message") if e["sender"] == self.bobby.id], ["bobby is fine"])
        self.assertEqual(self.of_type([e for e in events if e.get("code") == "rate_limited"], "error").__len__(), 0)
        await self.close_all()

    async def test_sending_works_again_after_the_window_passes(self):
        self.limit(2, seconds=10)
        clock = [1000.0]
        with mock.patch.object(consumer_module, "_now", lambda: clock[0]):
            a = await self.chat(self.alice)
            await a.send_json_to(self.say("1")); await a.send_json_to(self.say("2")); await a.send_json_to(self.say("3"))
            self.assertEqual(len(self.of_type(await self.drain(a), "error")), 1)

            clock[0] += 11  # the window has passed
            await a.send_json_to(self.say("4"))
            events = await self.drain(a)
            self.assertEqual([e["content"] for e in self.of_type(events, "chat_message")], ["4"])
            self.assertEqual(self.of_type(events, "error"), [])
        await self.close_all()

    async def test_pings_reads_and_delivery_acks_do_not_use_up_the_allowance(self):
        self.limit(2)
        a, b = await self.chat(self.alice), await self.chat(self.bobby)
        for _ in range(30):
            await b.send_json_to({"type": "ping"})
        await b.send_json_to({"type": "mark_read"})
        await b.send_json_to({"type": "delivered", "message_id": 1})
        await b.send_json_to(self.say("still allowed"))
        events = await self.drain(b)
        self.assertEqual(self.of_type(events, "error"), [])
        self.assertEqual([e["content"] for e in self.of_type(events, "chat_message")], ["still allowed"])
        await self.close_all()

    async def test_flooding_with_invalid_or_oversized_messages_is_limited_too(self):
        self.limit(3)
        a = await self.chat(self.alice)
        for _ in range(6):
            await a.send_json_to(self.say("x" * 5000))      # too long: refused...
        codes = [e["code"] for e in self.of_type(await self.drain(a), "error")]
        self.assertEqual(codes[:3], ["message_too_long"] * 3)  # ...for the first three
        self.assertEqual(set(codes[3:]), {"rate_limited"})     # then the flood limit takes over
        await self.close_all()

    async def test_the_real_default_is_generous_enough_for_normal_typing(self):
        self.assertGreaterEqual(consumer_module.RATE_LIMIT_MESSAGES / consumer_module.RATE_LIMIT_SECONDS, 1)


class PeekHistoryTests(RealtimeBase):
    async def _alice_sends(self, text="hi"):
        a = await self.chat(self.alice)
        await a.send_json_to({"type": "chat_message", "content": text})
        await self.drain(a)
        return a

    def get(self, user, suffix=""):
        client = APIClient(); client.force_authenticate(user)
        return sync_to_async(client.get)(f"/api/chat/rooms/{self.room.id}/messages/{suffix}")

    async def test_peek_loads_messages_without_marking_them_read(self):
        a = await self._alice_sends()
        response = await self.get(self.bobby, "?peek=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([m["content"] for m in response.json()], ["hi"])
        self.assertIsNone((await self.receipt(self.bobby)).read_at)         # not read
        events = await self.drain(a)
        self.assertEqual(self.of_type(events, "read_update"), [])            # alice gets no blue tick...
        self.assertEqual(len(self.of_type(events, "delivery_update")), 1)    # ...only the delivered one
        await self.close_all()

    async def test_peek_does_not_change_the_unread_count(self):
        await self._alice_sends()
        client = APIClient(); client.force_authenticate(self.bobby)
        await self.get(self.bobby, "?peek=1")
        rooms = (await sync_to_async(client.get)("/api/chat/rooms/")).json()
        self.assertEqual(rooms[0]["unread_count"], 1)

    async def test_peek_still_counts_as_delivered(self):
        await self._alice_sends()
        await self.get(self.bobby, "?peek=1")
        self.assertIsNotNone((await self.receipt(self.bobby)).delivered_at)

    async def test_normal_history_request_still_marks_read(self):
        a = await self._alice_sends()
        await self.get(self.bobby)                                        # no ?peek
        self.assertIsNotNone((await self.receipt(self.bobby)).read_at)
        self.assertEqual(len(self.of_type(await self.drain(a), "read_update")), 1)
        await self.close_all()

    async def test_only_peek_equal_to_1_counts(self):
        await self._alice_sends()
        await self.get(self.bobby, "?peek=0")
        self.assertIsNotNone((await self.receipt(self.bobby)).read_at)

    async def test_peek_does_not_bypass_membership(self):
        eve = await database_sync_to_async(self.alice.__class__.objects.create_user)("eve12", "e@x.com", "Pw12345!xyz")
        self.assertEqual((await self.get(eve, "?peek=1")).status_code, 403)

    async def test_ticks_for_the_sender_are_still_reported_with_peek(self):
        await self._alice_sends()
        response = await self.get(self.alice, "?peek=1")
        message = response.json()[0]
        self.assertEqual((message["delivered"], message["read"]), (False, False))
