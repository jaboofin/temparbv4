"""
Test Suite for TARB Indicator Confirmation Module
==================================================
Tests the 4-indicator confirmation layer extracted from SimpleDirect.
Covers: individual indicators, agreement scoring, conviction adjustment,
        edge cases, config, and realistic scenarios.
"""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.indicator_confirmation import (
    IndicatorConfirmation,
    IndicatorConfig,
    ConfirmationResult,
)


class TestBase(unittest.TestCase):
    def _make_ic(self, **overrides):
        config = IndicatorConfig(**overrides)
        return IndicatorConfirmation(config)

    @staticmethod
    def _gen_uptrend(start=90000.0, step=50.0, n=50):
        """Strong uptrend closes."""
        return [start + i * step for i in range(n)]

    @staticmethod
    def _gen_downtrend(start=90000.0, step=50.0, n=50):
        """Strong downtrend closes."""
        return [start - i * step for i in range(n)]

    @staticmethod
    def _gen_flat(price=90000.0, n=50):
        """Flat prices."""
        return [price] * n

    @staticmethod
    def _gen_choppy(start=90000.0, amplitude=100.0, period=6, n=50):
        """Sine wave / choppy closes."""
        return [start + amplitude * math.sin(2 * math.pi * i / period) for i in range(n)]


# ============================================================================
# 1. BASIC ADJUSTMENT (6 tests)
# ============================================================================

class TestBasicAdjustment(TestBase):

    def test_uptrend_boosts_up_conviction(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        adjusted = ic.adjust_conviction(0.70, "UP", closes)
        self.assertGreater(adjusted, 0.70)

    def test_uptrend_penalizes_down_conviction(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        adjusted = ic.adjust_conviction(0.70, "DOWN", closes)
        self.assertLess(adjusted, 0.70)

    def test_downtrend_boosts_down_conviction(self):
        ic = self._make_ic()
        closes = self._gen_downtrend()
        adjusted = ic.adjust_conviction(0.70, "DOWN", closes)
        self.assertGreater(adjusted, 0.70)

    def test_downtrend_penalizes_up_conviction(self):
        ic = self._make_ic()
        closes = self._gen_downtrend()
        adjusted = ic.adjust_conviction(0.70, "UP", closes)
        self.assertLess(adjusted, 0.70)

    def test_flat_market_near_neutral(self):
        ic = self._make_ic()
        closes = self._gen_flat()
        adjusted = ic.adjust_conviction(0.70, "UP", closes)
        # Flat market: indicators mostly neutral, small adjustment
        self.assertAlmostEqual(adjusted, 0.70, delta=0.08)

    def test_adjustment_bounded(self):
        ic = self._make_ic()
        closes = self._gen_uptrend(step=200.0)  # Very strong trend
        adjusted = ic.adjust_conviction(0.70, "UP", closes)
        # Max positive adjustment is 0.12
        self.assertLessEqual(adjusted, 0.70 + 0.12 + 0.001)


# ============================================================================
# 2. INDIVIDUAL INDICATORS (8 tests)
# ============================================================================

class TestIndividualIndicators(TestBase):

    def test_momentum_up(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        d, s = ic._eval_momentum(closes)
        self.assertEqual(d, "UP")
        self.assertGreater(s, 0)

    def test_momentum_down(self):
        ic = self._make_ic()
        closes = self._gen_downtrend()
        d, s = ic._eval_momentum(closes)
        self.assertEqual(d, "DOWN")
        self.assertGreater(s, 0)

    def test_momentum_flat(self):
        ic = self._make_ic()
        closes = self._gen_flat()
        d, s = ic._eval_momentum(closes)
        self.assertEqual(d, "HOLD")

    def test_rsi_uptrend(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        d, s = ic._eval_rsi(closes)
        # Strong uptrend should push RSI high -> UP or overbought DOWN
        self.assertIn(d, ["UP", "DOWN"])
        self.assertGreater(s, 0)

    def test_rsi_downtrend(self):
        ic = self._make_ic()
        closes = self._gen_downtrend()
        d, s = ic._eval_rsi(closes)
        self.assertIn(d, ["UP", "DOWN"])
        self.assertGreater(s, 0)

    def test_ema_cross_uptrend(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        d, s = ic._eval_ema_cross(closes)
        self.assertEqual(d, "UP")
        self.assertGreater(s, 0)

    def test_ema_cross_downtrend(self):
        ic = self._make_ic()
        closes = self._gen_downtrend()
        d, s = ic._eval_ema_cross(closes)
        self.assertEqual(d, "DOWN")
        self.assertGreater(s, 0)

    def test_macd_returns_direction(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        d, s = ic._eval_macd(closes)
        self.assertIn(d, ["UP", "DOWN", "HOLD"])


# ============================================================================
# 3. AGREEMENT COUNTING (5 tests)
# ============================================================================

class TestAgreementCounting(TestBase):

    def test_full_agreement_uptrend(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        result = ic.get_confirmation(0.70, "UP", closes)
        # Strong uptrend: most indicators should agree
        self.assertGreaterEqual(result.agree_count, 2)

    def test_full_disagreement(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        result = ic.get_confirmation(0.70, "DOWN", closes)
        # Going DOWN in uptrend: most should disagree
        self.assertGreaterEqual(result.disagree_count, 2)

    def test_agree_plus_disagree_plus_neutral_equals_4(self):
        ic = self._make_ic()
        closes = self._gen_choppy()
        result = ic.get_confirmation(0.70, "UP", closes)
        total = result.agree_count + result.disagree_count + result.neutral_count
        self.assertEqual(total, 4)

    def test_result_has_indicator_details(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        result = ic.get_confirmation(0.70, "UP", closes)
        self.assertIn("momentum", result.indicators)
        self.assertIn("rsi", result.indicators)
        self.assertIn("macd", result.indicators)
        self.assertIn("ema_cross", result.indicators)
        for name, info in result.indicators.items():
            self.assertIn("direction", info)
            self.assertIn("strength", info)

    def test_positive_adjustment_on_agreement(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        result = ic.get_confirmation(0.70, "UP", closes)
        if result.agree_count > result.disagree_count:
            self.assertGreater(result.adjustment, 0)


# ============================================================================
# 4. CONVICTION CLAMPING (5 tests)
# ============================================================================

class TestConvictionClamping(TestBase):

    def test_max_positive_capped(self):
        ic = self._make_ic(max_positive_adj=0.12)
        closes = self._gen_uptrend(step=500.0)
        result = ic.get_confirmation(0.85, "UP", closes)
        self.assertLessEqual(result.adjustment, 0.12)

    def test_max_negative_capped(self):
        ic = self._make_ic(max_negative_adj=0.15)
        closes = self._gen_uptrend(step=500.0)
        result = ic.get_confirmation(0.85, "DOWN", closes)
        self.assertGreaterEqual(result.adjustment, -0.15)

    def test_adjusted_never_below_zero(self):
        ic = self._make_ic()
        closes = self._gen_uptrend(step=500.0)
        adjusted = ic.adjust_conviction(0.05, "DOWN", closes)
        self.assertGreaterEqual(adjusted, 0.0)

    def test_adjusted_never_above_one(self):
        ic = self._make_ic()
        closes = self._gen_uptrend(step=500.0)
        adjusted = ic.adjust_conviction(0.95, "UP", closes)
        self.assertLessEqual(adjusted, 1.0)

    def test_custom_adjustment_weights(self):
        ic = self._make_ic(per_indicator_weight=0.10, max_positive_adj=0.20)
        closes = self._gen_uptrend()
        result = ic.get_confirmation(0.70, "UP", closes)
        # With higher weight, agreement produces larger adjustment
        if result.agree_count >= 2:
            self.assertGreater(abs(result.adjustment), 0.02)


# ============================================================================
# 5. EDGE CASES (6 tests)
# ============================================================================

class TestEdgeCases(TestBase):

    def test_too_few_candles(self):
        ic = self._make_ic(min_candles=30)
        closes = [90000.0 + i for i in range(10)]
        adjusted = ic.adjust_conviction(0.70, "UP", closes)
        self.assertEqual(adjusted, 0.70)  # No adjustment

    def test_empty_closes(self):
        ic = self._make_ic()
        adjusted = ic.adjust_conviction(0.70, "UP", [])
        self.assertEqual(adjusted, 0.70)

    def test_single_close(self):
        ic = self._make_ic()
        adjusted = ic.adjust_conviction(0.70, "UP", [90000.0])
        self.assertEqual(adjusted, 0.70)

    def test_disabled_returns_unchanged(self):
        ic = self._make_ic(enabled=False)
        closes = self._gen_uptrend()
        adjusted = ic.adjust_conviction(0.70, "UP", closes)
        self.assertEqual(adjusted, 0.70)

    def test_zero_conviction(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        adjusted = ic.adjust_conviction(0.0, "UP", closes)
        self.assertGreaterEqual(adjusted, 0.0)

    def test_full_conviction(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        adjusted = ic.adjust_conviction(1.0, "UP", closes)
        self.assertLessEqual(adjusted, 1.0)


# ============================================================================
# 6. PURE COMPUTATION FUNCTIONS (5 tests)
# ============================================================================

class TestPureComputation(TestBase):

    def test_ema_uptrend(self):
        data = [float(i) for i in range(50)]
        ema = IndicatorConfirmation._compute_ema(data, 10)
        # EMA of uptrend should end higher than start
        self.assertGreater(ema[-1], ema[0])

    def test_ema_short_data(self):
        data = [100.0, 101.0, 102.0]
        ema = IndicatorConfirmation._compute_ema(data, 10)
        self.assertEqual(len(ema), 3)  # Falls back to simple average

    def test_rsi_perfect_uptrend(self):
        closes = [100.0 + i for i in range(50)]
        rsi = IndicatorConfirmation._compute_rsi(closes, 14)
        self.assertGreater(rsi, 70)  # Overbought

    def test_rsi_perfect_downtrend(self):
        closes = [100.0 - i * 0.5 for i in range(50)]
        rsi = IndicatorConfirmation._compute_rsi(closes, 14)
        self.assertLess(rsi, 30)  # Oversold

    def test_macd_returns_three_values(self):
        closes = [100.0 + i * 0.1 for i in range(50)]
        result = IndicatorConfirmation._compute_macd(closes, 12, 26, 9)
        self.assertEqual(len(result), 3)


# ============================================================================
# 7. CANDLE FEED INTEGRATION (4 tests)
# ============================================================================

class TestCandleFeedIntegration(TestBase):
    """Test with candle-like data patterns."""

    def test_btc_realistic_uptrend(self):
        """BTC-like prices trending up from $88k."""
        ic = self._make_ic()
        base = 88000.0
        closes = [base + i * 15.0 + (i % 3) * 5.0 for i in range(50)]
        result = ic.get_confirmation(0.65, "UP", closes)
        self.assertIsInstance(result, ConfirmationResult)
        self.assertGreater(result.adjusted_conviction, 0.60)

    def test_eth_realistic_downtrend(self):
        """ETH-like prices trending down from $3200."""
        ic = self._make_ic()
        base = 3200.0
        closes = [base - i * 5.0 - (i % 4) * 2.0 for i in range(50)]
        result = ic.get_confirmation(0.65, "DOWN", closes)
        self.assertGreater(result.adjusted_conviction, 0.60)

    def test_sol_choppy(self):
        """SOL-like choppy market around $140."""
        ic = self._make_ic()
        closes = [140.0 + 2.0 * math.sin(i * 0.5) for i in range(50)]
        result = ic.get_confirmation(0.70, "UP", closes)
        # Choppy: adjustment should be small
        self.assertAlmostEqual(result.adjustment, 0.0, delta=0.10)

    def test_confirmation_result_fields(self):
        ic = self._make_ic()
        closes = self._gen_uptrend()
        result = ic.get_confirmation(0.70, "UP", closes)
        self.assertEqual(result.original_conviction, 0.70)
        self.assertEqual(result.direction, "UP")
        self.assertIsInstance(result.adjusted_conviction, float)
        self.assertIsInstance(result.adjustment, float)
        self.assertIsInstance(result.agree_count, int)
        self.assertIsInstance(result.disagree_count, int)
        self.assertIsInstance(result.neutral_count, int)


# ============================================================================
# 8. REALISTIC TARB SCENARIOS (5 tests)
# ============================================================================

class TestRealisticTarbScenarios(TestBase):

    def test_strong_signal_confirmed(self):
        """TARB detects big UP move (conv=0.80), indicators agree -> boost."""
        ic = self._make_ic()
        closes = self._gen_uptrend()
        adjusted = ic.adjust_conviction(0.80, "UP", closes)
        self.assertGreater(adjusted, 0.80)

    def test_weak_signal_opposed(self):
        """TARB detects marginal UP move (conv=0.62), indicators say DOWN -> penalize."""
        ic = self._make_ic()
        closes = self._gen_downtrend()
        adjusted = ic.adjust_conviction(0.62, "UP", closes)
        self.assertLess(adjusted, 0.62)

    def test_medium_signal_split_indicators(self):
        """TARB conv=0.70, indicators split -> small change."""
        ic = self._make_ic()
        closes = self._gen_choppy()
        adjusted = ic.adjust_conviction(0.70, "UP", closes)
        self.assertAlmostEqual(adjusted, 0.70, delta=0.08)

    def test_near_threshold_boost_saves_trade(self):
        """Conv=0.58 (below 0.60 threshold), strong agreement could boost to tradeable."""
        ic = self._make_ic()
        closes = self._gen_uptrend(step=100.0)
        adjusted = ic.adjust_conviction(0.58, "UP", closes)
        # If indicators strongly agree, could push above 0.60
        # This is the value add: saving good signals that barely miss threshold
        self.assertGreater(adjusted, 0.58)

    def test_above_threshold_penalty_kills_trade(self):
        """Conv=0.63 (barely above 0.60), strong disagreement could drop below."""
        ic = self._make_ic()
        closes = self._gen_downtrend(step=100.0)
        adjusted = ic.adjust_conviction(0.63, "UP", closes)
        # Indicators fighting direction -> drop conviction
        self.assertLess(adjusted, 0.63)


if __name__ == "__main__":
    unittest.main(verbosity=2)
