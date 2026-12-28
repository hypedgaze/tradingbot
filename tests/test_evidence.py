import unittest
from dataclasses import dataclass

from analysis.evidence import (
    MAX_CONVICTION,
    MIN_CONVICTION,
    build_evidence,
    detector_consensus,
    format_evidence,
)


@dataclass(frozen=True)
class FakeDetection:
    detector_id: str
    direction: str


def bullish_inputs(**overrides):
    defaults = dict(
        direction="BULLISH",
        price=25000.0,
        ema9=25050.0,
        ema21=24980.0,
        rsi=62.0,
        score=4,
        pcr=1.25,
        call_oi_change=-50000.0,
        put_oi_change=120000.0,
        call_wall=25500.0,
        put_wall=24800.0,
        opening_stage="ENTRY_TRIGGER",
        opening_direction="BULLISH",
        opening_volume_ratio=2.1,
        higher_timeframe_bias="BULLISH",
        detections=[FakeDetection(f"d{i}", "BULLISH") for i in range(8)],
        data_fresh=True,
        oi_available=True,
        room_to_range=200.0,
        expected_move=60.0,
    )
    defaults.update(overrides)
    return defaults


class ConsensusTests(unittest.TestCase):
    def test_directions_are_counted_from_dataclass_detections(self):
        detections = [
            FakeDetection("a", "BULLISH"),
            FakeDetection("b", "BULLISH"),
            FakeDetection("c", "BEARISH"),
            FakeDetection("d", "EXPANDING"),
        ]
        self.assertEqual(detector_consensus(detections), (2, 1, 1))

    def test_directions_are_counted_from_dict_detections(self):
        detections = [{"direction": "BEARISH"}, {"direction": "BULLISH"}]
        self.assertEqual(detector_consensus(detections), (1, 1, 0))

    def test_no_detections_counts_nothing(self):
        self.assertEqual(detector_consensus([]), (0, 0, 0))
        self.assertEqual(detector_consensus(None), (0, 0, 0))


class LedgerTests(unittest.TestCase):
    def test_a_clean_bullish_setup_has_no_veto_and_high_agreement(self):
        bundle = build_evidence(**bullish_inputs())
        self.assertIsNone(bundle.veto)
        self.assertGreater(bundle.agreement_ratio, 0.8)
        self.assertGreater(bundle.conviction, 0.5)
        self.assertTrue(bundle.supporting)

    def test_conviction_never_claims_certainty(self):
        bundle = build_evidence(**bullish_inputs())
        self.assertLessEqual(bundle.conviction, MAX_CONVICTION)

    def test_stale_data_vetoes_the_signal_outright(self):
        bundle = build_evidence(**bullish_inputs(data_fresh=False))
        self.assertIsNotNone(bundle.veto)
        self.assertIn("stale", bundle.veto)
        self.assertEqual(bundle.conviction, MIN_CONVICTION)

    def test_a_neutral_direction_is_vetoed(self):
        bundle = build_evidence(**bullish_inputs(direction="NEUTRAL / MIXED"))
        self.assertIsNotNone(bundle.veto)
        self.assertEqual(bundle.conviction, MIN_CONVICTION)

    def test_evidence_net_against_the_direction_is_vetoed(self):
        # Bullish claim on bearish structure throughout.
        bundle = build_evidence(**bullish_inputs(
            ema9=24900.0, ema21=25050.0, rsi=38.0, score=-4, pcr=0.7,
            call_oi_change=150000.0, put_oi_change=-40000.0,
            opening_stage="CONFIRMATION", opening_direction="BEARISH",
            higher_timeframe_bias="BEARISH",
            detections=[FakeDetection(f"d{i}", "BEARISH") for i in range(9)],
        ))
        self.assertIsNotNone(bundle.veto)
        self.assertIn("net against", bundle.veto)

    def test_a_disagreeing_higher_timeframe_is_recorded_as_opposition(self):
        bundle = build_evidence(**bullish_inputs(higher_timeframe_bias="BEARISH"))
        sources = [item.source for item in bundle.opposing]
        self.assertIn("Higher timeframe", sources)
        text = " ".join(item.observation for item in bundle.opposing)
        self.assertIn("counter-trend", text)

    def test_an_agreeing_higher_timeframe_raises_conviction(self):
        agreeing = build_evidence(**bullish_inputs(higher_timeframe_bias="BULLISH"))
        disagreeing = build_evidence(**bullish_inputs(higher_timeframe_bias="BEARISH"))
        self.assertGreater(agreeing.conviction, disagreeing.conviction)

    def test_a_missing_option_chain_is_listed_not_assumed(self):
        bundle = build_evidence(**bullish_inputs(oi_available=False))
        self.assertTrue(any("Option chain unavailable" in item for item in bundle.missing))

    def test_missing_inputs_reduce_conviction(self):
        full = build_evidence(**bullish_inputs())
        partial = build_evidence(**bullish_inputs(higher_timeframe_bias=None))
        self.assertLess(partial.conviction, full.conviction)

    def test_breadth_of_evidence_raises_conviction(self):
        narrow = build_evidence(**bullish_inputs(
            score=None, pcr=None, call_oi_change=None, put_oi_change=None,
            opening_stage=None, opening_direction=None, opening_volume_ratio=None,
            detections=None, higher_timeframe_bias=None, rsi=None,
        ))
        wide = build_evidence(**bullish_inputs())
        self.assertLess(narrow.conviction, wide.conviction)

    def test_an_overbought_rsi_argues_against_a_bullish_call(self):
        bundle = build_evidence(**bullish_inputs(rsi=76.0))
        self.assertIn("RSI", [item.source for item in bundle.opposing])

    def test_a_near_call_wall_argues_against_a_bullish_call(self):
        bundle = build_evidence(**bullish_inputs(call_wall=25030.0, expected_move=60.0))
        self.assertIn("Call wall", [item.source for item in bundle.opposing])

    def test_a_distant_call_wall_does_not_argue_against(self):
        bundle = build_evidence(**bullish_inputs(call_wall=25500.0, expected_move=60.0))
        self.assertNotIn("Call wall", [item.source for item in bundle.opposing])

    def test_insufficient_room_to_the_range_edge_argues_against(self):
        bundle = build_evidence(**bullish_inputs(room_to_range=10.0, expected_move=60.0))
        self.assertIn("Range position", [item.source for item in bundle.opposing])

    def test_a_mature_trend_argues_against_further_extension(self):
        bundle = build_evidence(**bullish_inputs(trend_maturity_percent=92.0))
        self.assertIn("Trend maturity", [item.source for item in bundle.opposing])

    def test_a_bearish_setup_mirrors_the_bullish_one(self):
        bundle = build_evidence(
            direction="BEARISH", price=25000.0, ema9=24950.0, ema21=25060.0,
            rsi=38.0, score=-4, pcr=0.72, call_oi_change=150000.0,
            put_oi_change=-40000.0, call_wall=25500.0, put_wall=24500.0,
            opening_stage="ENTRY_TRIGGER", opening_direction="BEARISH",
            opening_volume_ratio=2.1, higher_timeframe_bias="BEARISH",
            detections=[FakeDetection(f"d{i}", "BEARISH") for i in range(8)],
            data_fresh=True, oi_available=True, room_to_range=200.0,
            expected_move=60.0,
        )
        self.assertIsNone(bundle.veto)
        self.assertGreater(bundle.conviction, 0.5)

    def test_the_ledger_serialises_every_side(self):
        payload = build_evidence(**bullish_inputs(higher_timeframe_bias="BEARISH")).as_dict()
        for key in (
            "direction", "conviction", "agreement_ratio", "supporting",
            "opposing", "neutral", "missing", "veto", "headline",
        ):
            self.assertIn(key, payload)
        self.assertTrue(payload["supporting"])
        self.assertTrue(payload["opposing"])

    def test_every_observation_names_its_source(self):
        bundle = build_evidence(**bullish_inputs())
        for item in bundle.supporting + bundle.opposing + bundle.neutral:
            self.assertTrue(item.source)
            self.assertTrue(item.observation)


class FormattingTests(unittest.TestCase):
    def test_the_rendered_ledger_shows_both_sides(self):
        text = format_evidence(build_evidence(**bullish_inputs(higher_timeframe_bias="BEARISH")))
        self.assertIn("WHY —", text)
        self.assertIn("Conviction:", text)
        self.assertIn("For:", text)
        self.assertIn("Against:", text)

    def test_a_veto_is_shown_as_the_headline(self):
        text = format_evidence(build_evidence(**bullish_inputs(data_fresh=False)))
        self.assertIn("stale", text)


if __name__ == "__main__":
    unittest.main()
