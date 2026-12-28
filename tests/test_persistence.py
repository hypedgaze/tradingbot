import unittest
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from analysis.persistence import (
    HoldingPlan,
    build_holding_plan,
    directional_run_lengths,
    format_holding_plan,
    in_midday_lull,
    minutes_until,
    momentum_half_life,
    theta_breakeven_minutes,
    SESSION_CLOSE,
    SQUARE_OFF,
)

IST = ZoneInfo("Asia/Kolkata")


@dataclass
class FakePremium:
    entry_premium: float
    premium_at_target: float | None
    theta: float | None


@dataclass
class FakeScope:
    conservative_level: float | None = None
    projected_level: float | None = None
    premium: FakePremium | None = None


def ist(hour, minute):
    return datetime(2026, 12, 29, hour, minute, tzinfo=IST)


class ClockTests(unittest.TestCase):
    def test_minutes_until_counts_down_to_the_boundary(self):
        self.assertAlmostEqual(minutes_until(SESSION_CLOSE, ist(15, 0)), 30.0, places=3)

    def test_minutes_until_is_zero_once_the_boundary_has_passed(self):
        self.assertEqual(minutes_until(SQUARE_OFF, ist(15, 20)), 0.0)

    def test_the_midday_lull_is_recognised(self):
        self.assertTrue(in_midday_lull(ist(12, 30)))
        self.assertFalse(in_midday_lull(ist(10, 0)))
        self.assertFalse(in_midday_lull(ist(14, 0)))


class RunLengthTests(unittest.TestCase):
    def test_consecutive_same_direction_closes_form_one_run(self):
        runs = directional_run_lengths([100, 101, 102, 103, 102, 101, 104])
        # up up up (3), down down (2), up (1)
        self.assertEqual(runs, [3.0, 2.0, 1.0])

    def test_run_lengths_scale_with_the_candle_size(self):
        runs = directional_run_lengths([100, 101, 102], minutes_per_candle=5.0)
        self.assertEqual(runs, [10.0])

    def test_flat_closes_do_not_break_or_extend_a_run(self):
        self.assertEqual(directional_run_lengths([100, 101, 101, 102]), [2.0])

    def test_no_history_gives_no_runs(self):
        self.assertEqual(directional_run_lengths([]), [])
        self.assertEqual(directional_run_lengths([100]), [])


class HalfLifeTests(unittest.TestCase):
    def test_a_decaying_rise_has_a_half_life(self):
        self.assertIsNotNone(momentum_half_life(velocity=0.1, acceleration=-0.02))

    def test_a_building_rise_has_no_half_life(self):
        self.assertIsNone(momentum_half_life(velocity=0.1, acceleration=0.02))

    def test_a_decaying_fall_has_a_half_life(self):
        # Falling price, acceleration opposing: the decline is losing pace.
        self.assertIsNotNone(momentum_half_life(velocity=-0.1, acceleration=0.02))

    def test_a_building_fall_has_no_half_life(self):
        self.assertIsNone(momentum_half_life(velocity=-0.1, acceleration=-0.02))

    def test_a_flat_market_has_no_half_life(self):
        self.assertIsNone(momentum_half_life(velocity=0.0, acceleration=-0.02))


class ThetaTests(unittest.TestCase):
    def test_theta_breakeven_is_the_gain_divided_by_decay_per_minute(self):
        # 375 trading minutes per day: theta 10/day is 10/375 per minute.
        minutes = theta_breakeven_minutes(expected_premium_gain=10.0, theta_per_day=-10.0)
        self.assertAlmostEqual(minutes, 375.0, places=3)

    def test_no_projected_gain_gives_no_deadline(self):
        self.assertIsNone(theta_breakeven_minutes(None, -10.0))
        self.assertIsNone(theta_breakeven_minutes(-5.0, -10.0))

    def test_no_theta_gives_no_deadline(self):
        self.assertIsNone(theta_breakeven_minutes(10.0, None))
        self.assertIsNone(theta_breakeven_minutes(10.0, 0.0))


class HoldingPlanTests(unittest.TestCase):
    def plan(self, **overrides):
        defaults = dict(
            direction="BULLISH",
            spot=25000.0,
            velocity_percent_per_minute=0.02,
            acceleration=0.0,
            scope=FakeScope(conservative_level=25025.0, projected_level=25050.0),
            session_closes=[25000 + i * 5 for i in range(12)],
            minutes_per_candle=15.0,
            now=ist(10, 0),
        )
        defaults.update(overrides)
        return build_holding_plan(**defaults)

    def test_a_neutral_signal_proposes_no_window(self):
        plan = self.plan(direction="NEUTRAL / MIXED")
        self.assertIsNone(plan.hold_minutes_high)
        self.assertIn("no directional signal", plan.binding_constraint)

    def test_time_to_target_follows_the_realised_pace(self):
        # 0.02%/min of 25,000 is 5 points per minute; 50 points away is 10 min.
        plan = self.plan()
        self.assertAlmostEqual(plan.minutes_to_projected, 10.0, places=3)
        self.assertAlmostEqual(plan.minutes_to_first_objective, 5.0, places=3)

    def test_a_flat_pace_gives_no_time_to_target(self):
        plan = self.plan(velocity_percent_per_minute=0.0)
        self.assertIsNone(plan.minutes_to_projected)
        self.assertTrue(any("Pace is flat" in note for note in plan.notes))

    def test_the_window_never_runs_past_the_square_off(self):
        plan = self.plan(now=ist(15, 5), velocity_percent_per_minute=0.0001)
        self.assertLessEqual(plan.hold_minutes_high, 10.0)
        self.assertEqual(plan.binding_constraint, "session square-off at 15:15 IST")

    def test_a_decaying_pace_can_bind_the_window(self):
        plan = self.plan(
            velocity_percent_per_minute=0.02,
            acceleration=-0.01,
            scope=FakeScope(conservative_level=26000.0, projected_level=27000.0),
            session_closes=[25000 + i * 5 for i in range(40)],
        )
        self.assertEqual(plan.binding_constraint, "momentum half-life (pace is decaying)")

    def test_theta_can_bind_the_window(self):
        plan = self.plan(
            scope=FakeScope(
                conservative_level=25025.0,
                projected_level=25050.0,
                premium=FakePremium(entry_premium=100.0, premium_at_target=101.0, theta=-750.0),
            ),
            session_closes=[25000 + i * 5 for i in range(40)],
        )
        # Gain of 1 against 2/minute of decay: half a minute.
        self.assertAlmostEqual(plan.theta_breakeven_minutes, 0.5, places=3)
        self.assertEqual(plan.binding_constraint, "theta breakeven on the option premium")

    def test_realised_run_length_is_reported(self):
        plan = self.plan(session_closes=[100, 101, 102, 101, 102, 103, 104])
        self.assertIsNotNone(plan.observed_run_minutes_median)
        self.assertIsNotNone(plan.observed_run_minutes_max)

    def test_missing_history_is_called_out_rather_than_guessed(self):
        plan = self.plan(session_closes=[])
        self.assertIsNone(plan.observed_run_minutes_median)
        self.assertTrue(any("realised run length" in note for note in plan.notes))

    def test_a_mature_trend_is_flagged(self):
        plan = self.plan(today_range=270.0, average_daily_range=300.0)
        self.assertAlmostEqual(plan.trend_maturity_percent, 90.0, places=3)
        self.assertTrue(any("already used" in note for note in plan.notes))

    def test_the_midday_lull_is_noted_in_the_plan(self):
        plan = self.plan(now=ist(12, 30))
        self.assertTrue(plan.in_midday_lull)
        self.assertTrue(any("Midday lull" in note for note in plan.notes))

    def test_the_low_end_never_exceeds_the_high_end(self):
        plan = self.plan(now=ist(15, 10), velocity_percent_per_minute=0.0001)
        self.assertLessEqual(plan.hold_minutes_low, plan.hold_minutes_high)

    def test_a_window_shorter_than_the_first_objective_is_flagged(self):
        # Pace decays away before the first objective can be reached.
        plan = self.plan(
            velocity_percent_per_minute=0.021,
            acceleration=-0.004,
            scope=FakeScope(conservative_level=25070.0, projected_level=25140.0),
            session_closes=[25000 + i * 5 for i in range(40)],
        )
        self.assertIs(plan.reaches_first_objective, False)
        self.assertTrue(any("not expected to reach" in note for note in plan.notes))
        self.assertIn("Does not reach its first objective", format_holding_plan(plan))

    def test_a_window_that_does_reach_the_objective_is_not_flagged(self):
        plan = self.plan()
        self.assertIs(plan.reaches_first_objective, True)
        self.assertNotIn("Does not reach", format_holding_plan(plan))

    def test_a_window_with_no_width_renders_a_single_figure(self):
        plan = self.plan(
            velocity_percent_per_minute=0.021,
            acceleration=-0.004,
            scope=FakeScope(conservative_level=25070.0, projected_level=25140.0),
            session_closes=[25000 + i * 5 for i in range(40)],
        )
        text = format_holding_plan(plan)
        self.assertIn("Suggested window:", text)
        self.assertNotIn("–", text.split("\n")[1])

    def test_the_hard_exit_is_never_after_the_square_off(self):
        plan = self.plan(now=ist(14, 0), velocity_percent_per_minute=0.00001)
        self.assertLessEqual(plan.hard_exit_ist, "15:15 IST")


class FormattingTests(unittest.TestCase):
    def test_a_window_renders_with_its_binding_constraint(self):
        plan = build_holding_plan(
            direction="BULLISH", spot=25000.0,
            velocity_percent_per_minute=0.02, acceleration=0.0,
            scope=FakeScope(conservative_level=25025.0, projected_level=25050.0),
            session_closes=[25000 + i * 5 for i in range(12)],
            minutes_per_candle=15.0, now=ist(10, 0),
        )
        text = format_holding_plan(plan)
        self.assertIn("HOW LONG TO HOLD", text)
        self.assertIn("Hard exit by:", text)
        self.assertIn("Limited by:", text)
        self.assertIn("not predicted", text)

    def test_no_window_renders_the_reason_instead(self):
        plan = build_holding_plan(
            direction="NEUTRAL", spot=25000.0,
            velocity_percent_per_minute=0.0, acceleration=0.0,
            scope=FakeScope(), now=ist(10, 0),
        )
        self.assertIn("HOLD:", format_holding_plan(plan))


if __name__ == "__main__":
    unittest.main()
