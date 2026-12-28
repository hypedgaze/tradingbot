import tempfile
import unittest
from pathlib import Path

from database.live_store import LiveStore
from telegram_bot import parse_access_callback


class LiveStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = LiveStore(Path(self.temp_dir.name) / "test.db")

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def test_reports_are_deduplicated_by_candle(self):
        report = {"index_name": "NIFTY", "candle_timestamp": 123, "bias": "BULLISH"}
        self.assertTrue(self.store.save_report(report))
        self.assertFalse(self.store.save_report(report))
        self.assertEqual(self.store.latest_report("NIFTY")["bias"], "BULLISH")

    def test_alerts_are_deduplicated_and_delivery_is_per_user(self):
        alert_id = self.store.create_alert("NIFTY:123:BULLISH", "NIFTY", "test")
        self.assertIsNotNone(alert_id)
        self.assertIsNone(self.store.create_alert("NIFTY:123:BULLISH", "NIFTY", "test"))
        self.store.register_user("1", "admin", "Admin", approved=True)
        self.store.register_user("2", "member", "Member")
        self.assertEqual(self.store.user_status("2"), "PENDING")
        self.store.set_user_status("2", "APPROVED")
        recipients = [row["chat_id"] for row in self.store.list_users("APPROVED")]
        self.store.prepare_alert_deliveries(alert_id, recipients)
        deliveries = self.store.pending_deliveries()
        self.assertEqual({row["chat_id"] for row in deliveries}, {"1", "2"})
        self.store.mark_delivery_sent(deliveries[0]["delivery_id"])
        self.assertEqual(len(self.store.pending_deliveries()), 1)
        remaining = self.store.pending_deliveries()[0]
        self.store.mark_delivery_failed(remaining["delivery_id"], "NetworkError")
        self.assertEqual(self.store.pending_deliveries(), [])

    def test_access_callback_parser_accepts_only_approved_actions(self):
        self.assertEqual(
            parse_access_callback("access:APPROVED:1070319339"),
            ("APPROVED", "1070319339"),
        )
        self.assertEqual(
            parse_access_callback("access:REJECTED:1070319339"),
            ("REJECTED", "1070319339"),
        )
        self.assertIsNone(parse_access_callback("access:PENDING:1070319339"))
        self.assertIsNone(parse_access_callback("access:APPROVED:not-a-chat-id"))

    def test_first_start_and_repeated_pending_state_are_distinct(self):
        self.assertIsNone(self.store.user_status("1070319339"))
        self.assertEqual(
            self.store.register_user("1070319339", "member", "Member"),
            "PENDING",
        )
        self.assertEqual(self.store.user_status("1070319339"), "PENDING")
        self.assertEqual(
            self.store.register_user("1070319339", "member", "Member"),
            "PENDING",
        )
        self.assertTrue(self.store.resolve_pending_access("1070319339", "REJECTED"))
        self.assertEqual(
            self.store.register_user("1070319339", "member", "Member"),
            "PENDING",
        )

    def test_access_request_requires_pending_state_before_resolution(self):
        self.store.register_user("1070319339", "member", "Member")
        self.assertEqual(self.store.user_status("1070319339"), "PENDING")
        self.assertTrue(self.store.resolve_pending_access("1070319339", "APPROVED"))
        self.assertEqual(self.store.user_status("1070319339"), "APPROVED")
        self.assertFalse(self.store.resolve_pending_access("1070319339", "REJECTED"))

    def test_option_snapshots_return_incremental_oi(self):
        chain = [{
            "strike": 2500000,
            "ce": {"open_interest": 100, "volume_today": 10, "last_trade_price": 15000},
            "pe": {"open_interest": 200, "volume_today": 20, "last_trade_price": 12000},
        }]
        first = self.store.save_option_snapshot("NIFTY", "2026-12-31", 25000, chain, 1000)
        second_chain = [{
            "strike": 2500000,
            "ce": {"open_interest": 130, "volume_today": 12, "last_trade_price": 15500},
            "pe": {"open_interest": 180, "volume_today": 24, "last_trade_price": 11800},
        }]
        second = self.store.save_option_snapshot("NIFTY", "2026-12-31", 25010, second_chain, 1300)
        self.assertEqual(first, {})
        self.assertEqual(second[(25000.0, "CE")], 30)
        self.assertEqual(second[(25000.0, "PE")], -20)


if __name__ == "__main__":
    unittest.main()
