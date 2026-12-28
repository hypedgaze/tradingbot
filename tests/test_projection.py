import unittest
from datetime import datetime, timezone

from analysis.projection import (
    DEFAULT_HORIZON_CANDLES,
    build_scope,
    expected_move,
    format_scope,
    project_option_premium,
    select_actionable_leg,
)
from market.contracts import Instrument, OptionChain, OptionChainRow, OptionLeg

INSTRUMENT = Instrument("NIFTY", "Nifty 50", "10854", "NSE", "INDEX")


def chain(spot=25390.65):
    now = datetime.now(timezone.utc)
    rows = (
        OptionChainRow(
            strike=25350.0,
            call=OptionLeg("CE", ltp=70.15, open_interest=5674760, volume=500445920,
                           implied_volatility=14.11, delta=0.5401, gamma=0.00214,
                           theta=-37.59, vega=5.21),
            put=OptionLeg("PE", ltp=65.70, open_interest=5844605, volume=389739545,
                          implied_volatility=14.11, delta=-0.4599, gamma=0.00214,
                          theta=-37.59, vega=5.21),
        ),
        OptionChainRow(
            strike=25400.0,
            call=OptionLeg("CE", ltp=46.65, open_interest=12751310, volume=594979125,
                           implied_volatility=11.63, delta=0.4183, gamma=0.002556,
                           theta=-30.47, vega=5.13),
            put=OptionLeg("PE", ltp=91.10, open_interest=6997250, volume=286978835,
                          implied_volatility=11.63, delta=-0.5817, gamma=0.002556,
                          theta=-30.47, vega=5.13),
        ),
    )
    return OptionChain(INSTRUMENT, "2026-12-29", now, now, spot, rows, "sahi")


class ExpectedMoveTests(unittest.TestCase):
    def test_move_scales_with_the_square_root_of_the_horizon(self):
        self.assertAlmostEqual(expected_move(10.0, 4), 20.0)
        self.assertAlmostEqual(expected_move(10.0, 9), 30.0)
        self.assertAlmostEqual(expected_move(10.0, 1), 10.0)

    def test_missing_or_invalid_atr_returns_none(self):
        self.assertIsNone(expected_move(None, 4))
        self.assertIsNone(expected_move(0.0, 4))
        self.assertIsNone(expected_move(-5.0, 4))
        self.assertIsNone(expected_move(10.0, 0))


class LegSelectionTests(unittest.TestCase):
    def test_bullish_picks_the_atm_call_and_bearish_the_atm_put(self):
        strike, leg = select_actionable_leg(chain(), "BULLISH")
        self.assertEqual(strike, 25400.0)
        self.assertEqual(leg.option_type, "CE")
        strike, leg = select_actionable_leg(chain(), "BEARISH")
        self.assertEqual(strike, 25400.0)
        self.assertEqual(leg.option_type, "PE")

    def test_no_direction_and_no_chain_select_nothing(self):
        self.assertEqual(select_actionable_leg(chain(), "NEUTRAL / MIXED"), (None, None))
        self.assertEqual(select_actionable_leg(None, "BULLISH"), (None, None))


class PremiumProjectionTests(unittest.TestCase):
    def test_call_premium_follows_delta_gamma_and_theta(self):
        projection = project_option_premium(
            option_type="CE", strike=25400.0, entry_premium=46.65,
            delta=0.4183, gamma=0.002556, theta=-30.47,
            move_to_target=60.0, move_to_stop=-30.0, horizon_minutes=20.0,
        )
        theta_cost = 30.47 * (20.0 / 375.0)
        expected_up = 46.65 + 0.4183 * 60 + 0.5 * 0.002556 * 3600 - theta_cost
        expected_down = 46.65 + 0.4183 * -30 + 0.5 * 0.002556 * 900 - theta_cost
        self.assertAlmostEqual(projection.premium_at_target, expected_up, places=6)
        self.assertAlmostEqual(projection.premium_at_stop, expected_down, places=6)
        self.assertGreater(projection.premium_at_target, projection.entry_premium)
        self.assertLess(projection.premium_at_stop, projection.entry_premium)

    def test_put_premium_rises_on_a_down_move(self):
        projection = project_option_premium(
            option_type="PE", strike=25400.0, entry_premium=91.10,
            delta=-0.5817, gamma=0.002556, theta=-30.47,
            move_to_target=-60.0, move_to_stop=30.0, horizon_minutes=20.0,
        )
        self.assertGreater(projection.premium_at_target, projection.entry_premium)
        self.assertLess(projection.premium_at_stop, projection.entry_premium)

    def test_premium_never_projects_below_zero(self):
        projection = project_option_premium(
            option_type="CE", strike=25400.0, entry_premium=5.0,
            delta=0.42, gamma=0.0, theta=-30.0,
            move_to_target=-500.0, move_to_stop=-500.0, horizon_minutes=20.0,
        )
        self.assertEqual(projection.premium_at_target, 0.0)

    def test_missing_delta_or_premium_yields_no_projection(self):
        self.assertIsNone(project_option_premium(
            option_type="CE", strike=1.0, entry_premium=10.0, delta=None,
            gamma=None, theta=None, move_to_target=10.0, move_to_stop=-5.0,
            horizon_minutes=20.0))
        self.assertIsNone(project_option_premium(
            option_type="CE", strike=1.0, entry_premium=None, delta=0.5,
            gamma=None, theta=None, move_to_target=10.0, move_to_stop=-5.0,
            horizon_minutes=20.0))


class ScopeTests(unittest.TestCase):
    def test_bullish_scope_projects_upward_levels_and_call_premium(self):
        scope = build_scope(
            direction="BULLISH", spot=25390.65, atr=18.0,
            range_high=25500.0, range_low=25300.0, chain=chain(),
        )
        self.assertGreater(scope.conservative_level, scope.spot)
        self.assertGreater(scope.projected_level, scope.conservative_level)
        self.assertGreater(scope.stretch_level, scope.projected_level)
        self.assertLess(scope.invalidation_level, scope.spot)
        self.assertAlmostEqual(scope.room_to_range, 25500.0 - 25390.65, places=6)
        self.assertIsNotNone(scope.premium)
        self.assertEqual(scope.premium.option_type, "CE")
        self.assertIn("climb", format_scope(scope))

    def test_bearish_scope_projects_downward_levels_and_put_premium(self):
        scope = build_scope(
            direction="BEARISH", spot=25390.65, atr=18.0,
            range_high=25500.0, range_low=25300.0, chain=chain(),
        )
        self.assertLess(scope.conservative_level, scope.spot)
        self.assertLess(scope.projected_level, scope.conservative_level)
        self.assertGreater(scope.invalidation_level, scope.spot)
        self.assertEqual(scope.premium.option_type, "PE")
        self.assertIn("fall", format_scope(scope))

    def test_neutral_signal_gets_no_scope(self):
        scope = build_scope(direction="NEUTRAL / MIXED", spot=25390.65, atr=18.0, chain=chain())
        self.assertIsNone(scope.expected_move)
        self.assertIsNone(scope.projected_level)
        self.assertIn("No directional signal", format_scope(scope))

    def test_missing_atr_reports_unavailable_rather_than_guessing(self):
        scope = build_scope(direction="BULLISH", spot=25390.65, atr=None, chain=chain())
        self.assertIsNone(scope.projected_level)
        self.assertIn("ATR unavailable", format_scope(scope))

    def test_scope_without_a_chain_still_projects_index_levels(self):
        scope = build_scope(direction="BULLISH", spot=25390.65, atr=18.0, chain=None)
        self.assertIsNotNone(scope.projected_level)
        self.assertIsNone(scope.premium)

    def test_horizon_default_is_applied(self):
        scope = build_scope(direction="BULLISH", spot=100.0, atr=1.0)
        self.assertEqual(scope.horizon_candles, DEFAULT_HORIZON_CANDLES)
        self.assertAlmostEqual(scope.expected_move, 2.0)


if __name__ == "__main__":
    unittest.main()
