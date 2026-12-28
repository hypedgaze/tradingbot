"""Tests for the administrator approval gate.

A person who contacts the bot must be registered as PENDING, the administrator
must receive an approve/reject prompt, and only an approved person may use the
bot or receive alerts.
"""

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path

from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler

from database.live_store import LiveStore
from telegram_bot import build_application, deliver_pending_alerts

ADMIN_ID = "500100"


class _Message:
    def __init__(self, text=""):
        self.text = text
        self.replies = []

    async def reply_text(self, text, reply_markup=None, **kwargs):
        buttons = _buttons(reply_markup)
        self.replies.append({"text": text, "buttons": buttons})

    @property
    def last(self):
        return self.replies[-1]["text"] if self.replies else ""


class _Chat:
    def __init__(self, chat_id, chat_type="private"):
        self.id = chat_id
        self.type = chat_type


class _User:
    def __init__(self, user_id, username=None, first_name=None):
        self.id = user_id
        self.username = username
        self.first_name = first_name
        self.full_name = first_name


class _Query:
    def __init__(self, data):
        self.data = data
        self.answers = []
        self.edits = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)


class _Update:
    def __init__(self, message=None, chat=None, user=None, callback_query=None):
        self.effective_message = message
        self.effective_chat = chat
        self.effective_user = user
        self.callback_query = callback_query


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self.sent.append({
            "to": str(chat_id), "text": text, "buttons": _buttons(reply_markup),
        })

    def to(self, chat_id):
        return [item for item in self.sent if item["to"] == str(chat_id)]


class _Context:
    def __init__(self, bot, args=None):
        self.bot = bot
        self.args = args or []


def _buttons(reply_markup):
    if reply_markup is None:
        return []
    return [
        (button.text, button.callback_data)
        for row in reply_markup.inline_keyboard
        for button in row
    ]


class AccessApprovalTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = LiveStore(Path(self._temp.name) / "access.db")
        self.addCleanup(self.store.close)
        self.store.register_user(ADMIN_ID, "admin", "Administrator", approved=True)
        self.app = build_application("0:token", self.store, ADMIN_ID, lambda: "status", None)
        self.bot = _Bot()

    def _handler(self, kind, name=None):
        for group in self.app.handlers.values():
            for handler in group:
                if kind == "command" and isinstance(handler, CommandHandler) and name in handler.commands:
                    return handler.callback
                if kind == "callback" and isinstance(handler, CallbackQueryHandler):
                    return handler.callback
                if kind == "message" and isinstance(handler, MessageHandler):
                    return handler.callback
        raise AssertionError(f"handler not registered: {kind} {name}")

    def _send_start(self, user_id, username="newcomer", first_name="New Comer"):
        message = _Message("/start")
        asyncio.run(self._handler("command", "start")(
            _Update(message, _Chat(user_id), _User(user_id, username, first_name)),
            _Context(self.bot),
        ))
        return message

    def _send_text(self, user_id, text="hello", username="lurker", first_name="Lurker",
                   chat_type="private"):
        message = _Message(text)
        asyncio.run(self._handler("message")(
            _Update(message, _Chat(user_id, chat_type), _User(user_id, username, first_name)),
            _Context(self.bot),
        ))
        return message

    def _press(self, data, pressed_by=ADMIN_ID):
        query = _Query(data)
        asyncio.run(self._handler("callback")(
            _Update(callback_query=query, user=_User(int(pressed_by), "u", "U")),
            _Context(self.bot),
        ))
        return query

    # --- registration and notification ---------------------------------

    def test_start_registers_pending_and_prompts_the_admin_with_two_buttons(self):
        self._send_start(777001)
        self.assertEqual(self.store.user_status("777001"), "PENDING")

        notifications = self.bot.to(ADMIN_ID)
        self.assertEqual(len(notifications), 1)
        self.assertIn("777001", notifications[0]["text"])
        self.assertEqual(notifications[0]["buttons"], [
            ("✅ Approve", "access:APPROVED:777001"),
            ("❌ Reject", "access:REJECTED:777001"),
        ])

    def test_a_plain_message_also_registers_and_prompts(self):
        """A person who writes 'hi' instead of /start must not be ignored."""
        message = self._send_text(777002)
        self.assertEqual(self.store.user_status("777002"), "PENDING")
        self.assertEqual(len(self.bot.to(ADMIN_ID)), 1)
        self.assertEqual(self.bot.to(ADMIN_ID)[0]["buttons"][0][1], "access:APPROVED:777002")
        self.assertIn("Access request sent", message.last)

    def test_a_group_message_registers_nobody(self):
        self._send_text(777003, chat_type="group")
        self.assertIsNone(self.store.user_status("777003"))
        self.assertEqual(self.bot.to(ADMIN_ID), [])

    def test_repeat_contact_does_not_spam_the_admin(self):
        self._send_start(777004)
        self._send_start(777004)
        self._send_text(777004)
        self.assertEqual(len(self.bot.to(ADMIN_ID)), 1)

    def test_the_admin_is_reminded_once_the_cooldown_passes(self):
        """A missed notification must stay recoverable."""
        self._send_start(777005)
        self.assertEqual(len(self.bot.to(ADMIN_ID)), 1)

        connection = sqlite3.connect(self.store.db_path)
        connection.execute(
            "UPDATE telegram_users SET request_notified_at=0 WHERE chat_id='777005'")
        connection.commit()
        connection.close()

        self._send_start(777005)
        notifications = self.bot.to(ADMIN_ID)
        self.assertEqual(len(notifications), 2)
        self.assertIn("still waiting", notifications[1]["text"])
        self.assertEqual(notifications[1]["buttons"][0][1], "access:APPROVED:777005")

    def test_the_admin_is_auto_approved_and_never_queued(self):
        self._send_start(int(ADMIN_ID), "admin", "Administrator")
        self.assertEqual(self.store.user_status(ADMIN_ID), "APPROVED")
        self.assertEqual(self.bot.to(ADMIN_ID), [])

    # --- approval and rejection ----------------------------------------

    def test_approve_button_grants_access_and_tells_the_user(self):
        self._send_start(777006)
        query = self._press("access:APPROVED:777006")

        self.assertEqual(self.store.user_status("777006"), "APPROVED")
        self.assertIn("approved", query.edits[0].lower())
        self.assertTrue(self.bot.to("777006"))
        self.assertIn("alerts", self.bot.to("777006")[0]["text"].lower())

    def test_reject_button_denies_access_and_tells_the_user(self):
        self._send_start(777007)
        query = self._press("access:REJECTED:777007")

        self.assertEqual(self.store.user_status("777007"), "REJECTED")
        self.assertIn("rejected", query.edits[0].lower())
        self.assertIn("rejected", self.bot.to("777007")[0]["text"].lower())

    def test_only_the_admin_may_press_the_buttons(self):
        self._send_start(777008)
        query = self._press("access:APPROVED:777008", pressed_by="999999")

        self.assertEqual(self.store.user_status("777008"), "PENDING")
        self.assertEqual(query.answers, ["Administrator only."])
        self.assertEqual(query.edits, [])

    def test_a_resolved_request_cannot_be_resolved_twice(self):
        self._send_start(777009)
        self._press("access:APPROVED:777009")
        second = self._press("access:REJECTED:777009")

        self.assertEqual(self.store.user_status("777009"), "APPROVED")
        self.assertIn("already been resolved", second.edits[0])

    def test_a_malformed_callback_is_refused(self):
        query = self._press("access:DELETE:777010")
        self.assertEqual(query.answers, ["Invalid access request action."])

    def test_pending_lists_each_request_with_its_own_buttons(self):
        self._send_start(777011, "one", "One")
        self._send_start(777012, "two", "Two")

        message = _Message("/pending")
        asyncio.run(self._handler("command", "pending")(
            _Update(message, _Chat(int(ADMIN_ID)), _User(int(ADMIN_ID), "admin", "Administrator")),
            _Context(self.bot),
        ))
        with_buttons = [reply for reply in message.replies if reply["buttons"]]
        self.assertEqual(len(with_buttons), 2)
        self.assertEqual(
            sorted(reply["buttons"][0][1] for reply in with_buttons),
            ["access:APPROVED:777011", "access:APPROVED:777012"],
        )

    def test_pending_is_admin_only(self):
        message = _Message("/pending")
        asyncio.run(self._handler("command", "pending")(
            _Update(message, _Chat(777013), _User(777013, "x", "X")), _Context(self.bot),
        ))
        self.assertEqual(message.last, "Administrator only.")

    # --- the gate actually gates ---------------------------------------

    def test_an_unapproved_user_cannot_read_market_data(self):
        self._send_start(777014)
        for command in ("market", "signals", "status", "opening"):
            message = _Message(f"/{command}")
            asyncio.run(self._handler("command", command)(
                _Update(message, _Chat(777014), _User(777014, "x", "X")), _Context(self.bot),
            ))
            self.assertIn("not approved", message.last.lower(), command)

    def test_a_rejected_user_stays_blocked(self):
        self._send_start(777015)
        self._press("access:REJECTED:777015")
        message = _Message("/market")
        asyncio.run(self._handler("command", "market")(
            _Update(message, _Chat(777015), _User(777015, "x", "X")), _Context(self.bot),
        ))
        self.assertIn("not approved", message.last.lower())

    def test_alerts_reach_approved_users_only(self):
        self._send_start(777016)   # approved below
        self._send_start(777017)   # left pending
        self._press("access:APPROVED:777016")

        self.store.create_alert("NIFTY:1:BULLISH", "NIFTY", "alert body")

        class _App:
            def __init__(self, bot):
                self.bot = bot

        delivery_bot = _Bot()
        asyncio.run(deliver_pending_alerts(_App(delivery_bot), self.store, None))

        recipients = {item["to"] for item in delivery_bot.sent}
        self.assertIn("777016", recipients)
        self.assertNotIn("777017", recipients)
        self.assertIn(ADMIN_ID, recipients)

    def test_approval_takes_effect_for_the_next_alert(self):
        self._send_start(777018)

        class _App:
            def __init__(self, bot):
                self.bot = bot

        before = _Bot()
        self.store.create_alert("NIFTY:1:BULLISH", "NIFTY", "first")
        asyncio.run(deliver_pending_alerts(_App(before), self.store, None))
        self.assertNotIn("777018", {item["to"] for item in before.sent})

        self._press("access:APPROVED:777018")

        after = _Bot()
        self.store.create_alert("NIFTY:2:BEARISH", "NIFTY", "second")
        asyncio.run(deliver_pending_alerts(_App(after), self.store, None))
        self.assertIn("777018", {item["to"] for item in after.sent})


class NotificationClaimTests(unittest.TestCase):
    """The cooldown lives in the store so it survives a restart."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = LiveStore(Path(self._temp.name) / "claim.db")
        self.addCleanup(self.store.close)

    def test_claim_is_granted_once_inside_the_cooldown(self):
        self.store.register_user("900001", "u", "U")
        self.assertTrue(self.store.claim_access_request_notification("900001", 3600))
        self.assertFalse(self.store.claim_access_request_notification("900001", 3600))

    def test_a_zero_cooldown_always_grants(self):
        self.store.register_user("900002", "u", "U")
        self.assertTrue(self.store.claim_access_request_notification("900002", 0))
        self.assertTrue(self.store.claim_access_request_notification("900002", 0))

    def test_only_pending_users_are_announced(self):
        self.store.register_user("900003", "u", "U", approved=True)
        self.assertFalse(self.store.claim_access_request_notification("900003", 0))

    def test_an_unknown_user_is_not_announced(self):
        self.assertFalse(self.store.claim_access_request_notification("900004", 0))

    def test_get_user_exposes_the_notification_timestamp(self):
        self.store.register_user("900005", "u", "U")
        self.assertEqual(self.store.get_user("900005")["request_notified_at"], 0)
        self.store.claim_access_request_notification("900005", 0)
        self.assertGreater(self.store.get_user("900005")["request_notified_at"], 0)
        self.assertIsNone(self.store.get_user("nobody"))


if __name__ == "__main__":
    unittest.main()
