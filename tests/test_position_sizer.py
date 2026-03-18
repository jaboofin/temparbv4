"""
Test Suite for GRIDPHANTOM-TARB Module 4: Conviction-Scaled Position Sizing
=============================================================================
Covers: conviction tiers, bankroll caps, base % interpolation, drawdown
integration, hard limits, edge cases, config validation, sizing info,
and realistic trading scenarios.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.position_sizer import PositionSizer, SizerConfig


class TestBase(unittest.TestCase):
    """Base with helper to create sizers."""

    def _make_sizer(self, **overrides):
        config = SizerConfig(**overrides)
        return PositionSizer(config)


# ============================================================================
# 1. CONVICTION TIER MULTIPLIERS (7 tests)
# ============================================================================

class TestConvictionTiers(TestBase):
    """Test conviction → multiplier lookup at each tier."""

    def test_marginal_conviction(self):
        sizer = self._make_sizer()
        # 0.65 conviction, $1000 bankroll (full), no drawdown
        size = sizer.compute_size(0.65, 1000.0)
        # 1000 * 0.45 * 0.5 = 225 → capped at 50
        self.assertEqual(size, 50.0)

    def test_standard_conviction(self):
        sizer = self._make_sizer()
        size = sizer.compute_size(0.75, 1000.0)
        # 1000 * 0.45 * 0.75 = 337.5 → capped at 50
        self.assertEqual(size, 50.0)

    def test_high_conviction(self):
        sizer = self._make_sizer()
        size = sizer.compute_size(0.85, 1000.0)
        # 1000 * 0.45 * 1.0 = 450 → capped at 50
        self.assertEqual(size, 50.0)

    def test_very_high_conviction(self):
        sizer = self._make_sizer()
        size = sizer.compute_size(0.92, 1000.0)
        # 1000 * 0.45 * 1.3 = 585 → capped at 50
        self.assertEqual(size, 50.0)

    def test_extreme_conviction(self):
        sizer = self._make_sizer()
        size = sizer.compute_size(0.97, 1000.0)
        # 1000 * 0.45 * 1.6 = 720 → capped at 50
        self.assertEqual(size, 50.0)

    def test_below_minimum_conviction(self):
        sizer = self._make_sizer()
        size = sizer.compute_size(0.55, 1000.0)
        # Below 0.60 minimum → 0
        self.assertEqual(size, 0.0)

    def test_exact_tier_boundaries(self):
        sizer = self._make_sizer(max_order_usd=10000.0)  # Remove cap for clarity
        # Test at exact boundary points
        # 0.60 → Marginal (0.5x)
        s1 = sizer.compute_size(0.60, 1000.0)
        self.assertAlmostEqual(s1, 1000.0 * 0.45 * 0.5, places=2)
        # 0.70 → Standard (0.75x)
        s2 = sizer.compute_size(0.70, 1000.0)
        self.assertAlmostEqual(s2, 1000.0 * 0.45 * 0.75, places=2)
        # 0.80 → High (1.0x)
        s3 = sizer.compute_size(0.80, 1000.0)
        self.assertAlmostEqual(s3, 1000.0 * 0.45 * 1.0, places=2)
        # 0.90 → Very High (1.3x)
        s4 = sizer.compute_size(0.90, 1000.0)
        self.assertAlmostEqual(s4, 1000.0 * 0.45 * 1.3, places=2)
        # 0.95 → Extreme (1.6x)
        s5 = sizer.compute_size(0.95, 1000.0)
        self.assertAlmostEqual(s5, 1000.0 * 0.45 * 1.6, places=2)


# ============================================================================
# 2. BANKROLL-TIERED CAPS (8 tests)
# ============================================================================

class TestBankrollCaps(TestBase):
    """Test that multiplier caps are enforced based on bankroll size."""

    def test_small_bankroll_caps_at_1x(self):
        """Below $200: extreme conviction still capped at 1.0x."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        # $100 bankroll, extreme conviction (1.6x → capped to 1.0x)
        size = sizer.compute_size(0.97, 100.0)
        # 100 * 0.25 (small base) * 1.0 (capped) = 25
        self.assertAlmostEqual(size, 25.0, places=2)

    def test_small_bankroll_allows_downscaling(self):
        """Below $200: marginal conviction (0.5x) still works."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.65, 100.0)
        # 100 * 0.25 * 0.5 = 12.5
        self.assertAlmostEqual(size, 12.50, places=2)

    def test_small_bankroll_high_conviction_no_boost(self):
        """Below $200: very high conviction (1.3x) capped to 1.0x."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.92, 150.0)
        # 150 * 0.25 * 1.0 (capped from 1.3) = 37.5
        self.assertAlmostEqual(size, 37.50, places=2)

    def test_mid_bankroll_caps_at_1_3x(self):
        """$200-$500: extreme conviction (1.6x) capped to 1.3x."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.97, 350.0)
        # base_pct interpolated: 0.25 + (150/300) * 0.20 = 0.35
        # 350 * 0.35 * 1.3 (capped from 1.6) = 159.25
        self.assertAlmostEqual(size, 159.25, places=2)

    def test_mid_bankroll_allows_1_3x(self):
        """$200-$500: very high conviction (1.3x) is NOT capped."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.92, 350.0)
        # 350 * 0.35 * 1.3 = 159.25
        self.assertAlmostEqual(size, 159.25, places=2)

    def test_full_bankroll_no_cap(self):
        """Above $500: all multipliers unlocked."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.97, 600.0)
        # 600 * 0.45 * 1.6 = 432
        self.assertAlmostEqual(size, 432.0, places=2)

    def test_at_small_boundary_exact(self):
        """Exactly $200: should be mid tier (caps at 1.3x)."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.97, 200.0)
        # base_pct = 0.25 (at boundary, progress=0)
        # 200 * 0.25 * 1.3 (capped from 1.6) = 65
        self.assertAlmostEqual(size, 65.0, places=2)

    def test_at_mid_boundary_exact(self):
        """Exactly $500: should be full tier."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.97, 500.0)
        # 500 * 0.45 * 1.6 = 360
        self.assertAlmostEqual(size, 360.0, places=2)


# ============================================================================
# 3. BASE PERCENTAGE INTERPOLATION (5 tests)
# ============================================================================

class TestBasePctInterpolation(TestBase):
    """Test linear interpolation of base % between bankroll tiers."""

    def test_small_bankroll_uses_small_pct(self):
        sizer = self._make_sizer()
        info = sizer.get_sizing_info(0.85, 50.0)
        self.assertEqual(info["base_pct"], 0.25)

    def test_full_bankroll_uses_full_pct(self):
        sizer = self._make_sizer()
        info = sizer.get_sizing_info(0.85, 600.0)
        self.assertEqual(info["base_pct"], 0.45)

    def test_mid_bankroll_interpolates(self):
        sizer = self._make_sizer()
        # At $350 (midpoint of 200-500 range, progress = 0.5)
        info = sizer.get_sizing_info(0.85, 350.0)
        # 0.25 + 0.5 * (0.45 - 0.25) = 0.35
        self.assertAlmostEqual(info["base_pct"], 0.35, places=4)

    def test_interpolation_at_quarter(self):
        sizer = self._make_sizer()
        # $275 → progress = 75/300 = 0.25
        info = sizer.get_sizing_info(0.85, 275.0)
        # 0.25 + 0.25 * 0.20 = 0.30
        self.assertAlmostEqual(info["base_pct"], 0.30, places=4)

    def test_interpolation_at_three_quarter(self):
        sizer = self._make_sizer()
        # $425 → progress = 225/300 = 0.75
        info = sizer.get_sizing_info(0.85, 425.0)
        # 0.25 + 0.75 * 0.20 = 0.40
        self.assertAlmostEqual(info["base_pct"], 0.40, places=4)


# ============================================================================
# 4. DRAWDOWN INTEGRATION (6 tests)
# ============================================================================

class TestDrawdownIntegration(TestBase):
    """Test interaction with Module 3 drawdown multipliers."""

    def test_green_tier_no_change(self):
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.85, 1000.0, drawdown_mult=1.0)
        self.assertAlmostEqual(size, 450.0, places=2)

    def test_yellow_tier_halves(self):
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.85, 1000.0, drawdown_mult=0.5)
        self.assertAlmostEqual(size, 225.0, places=2)

    def test_orange_tier_quarters(self):
        sizer = self._make_sizer(max_order_usd=10000.0)
        size = sizer.compute_size(0.85, 1000.0, drawdown_mult=0.25)
        self.assertAlmostEqual(size, 112.50, places=2)

    def test_red_tier_zero(self):
        sizer = self._make_sizer()
        size = sizer.compute_size(0.85, 1000.0, drawdown_mult=0.0)
        self.assertEqual(size, 0.0)

    def test_double_compression_small_bankroll(self):
        """Small bankroll + drawdown YELLOW + marginal conviction = heavily reduced."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        # $100 bankroll, marginal (0.5x), YELLOW (0.5x)
        size = sizer.compute_size(0.65, 100.0, drawdown_mult=0.5)
        # 100 * 0.25 * 0.5 * 0.5 = 6.25
        self.assertAlmostEqual(size, 6.25, places=2)

    def test_triple_compression_worst_case(self):
        """Small bankroll + ORANGE + marginal = maximum compression."""
        sizer = self._make_sizer(max_order_usd=10000.0)
        # $100, marginal (0.5x), ORANGE (0.25x)
        size = sizer.compute_size(0.65, 100.0, drawdown_mult=0.25)
        # 100 * 0.25 * 0.5 * 0.25 = 3.125 → 3.12
        self.assertAlmostEqual(size, 3.12, places=2)


# ============================================================================
# 5. HARD LIMITS (5 tests)
# ============================================================================

class TestHardLimits(TestBase):
    """Test min/max order USD clamping."""

    def test_max_order_cap(self):
        sizer = self._make_sizer(max_order_usd=50.0)
        size = sizer.compute_size(0.97, 1000.0)
        self.assertEqual(size, 50.0)

    def test_min_order_floor(self):
        """Size below min_order returns 0 (too small to trade)."""
        sizer = self._make_sizer(min_order_usd=5.0, max_order_usd=10000.0)
        # Tiny bankroll: $10 * 0.25 * 0.5 * 0.25 = 0.3125 < 5.0
        size = sizer.compute_size(0.65, 10.0, drawdown_mult=0.25)
        self.assertEqual(size, 0.0)

    def test_custom_max_order(self):
        sizer = self._make_sizer(max_order_usd=25.0)
        size = sizer.compute_size(0.85, 500.0)
        # 500 * 0.45 * 1.0 = 225 → capped at 25
        self.assertEqual(size, 25.0)

    def test_size_just_above_min(self):
        sizer = self._make_sizer(min_order_usd=1.0, max_order_usd=10000.0)
        # 8 * 0.25 * 0.5 = 1.0 — exactly at floor
        size = sizer.compute_size(0.65, 8.0)
        self.assertEqual(size, 1.0)

    def test_size_just_below_min(self):
        sizer = self._make_sizer(min_order_usd=1.0, max_order_usd=10000.0)
        # 7 * 0.25 * 0.5 = 0.875 < 1.0
        size = sizer.compute_size(0.65, 7.0)
        self.assertEqual(size, 0.0)


# ============================================================================
# 6. EDGE CASES (6 tests)
# ============================================================================

class TestEdgeCases(TestBase):
    """Test boundary conditions and unusual inputs."""

    def test_zero_bankroll(self):
        sizer = self._make_sizer()
        self.assertEqual(sizer.compute_size(0.85, 0.0), 0.0)

    def test_negative_bankroll(self):
        sizer = self._make_sizer()
        self.assertEqual(sizer.compute_size(0.85, -50.0), 0.0)

    def test_zero_conviction(self):
        sizer = self._make_sizer()
        self.assertEqual(sizer.compute_size(0.0, 1000.0), 0.0)

    def test_negative_conviction(self):
        sizer = self._make_sizer()
        self.assertEqual(sizer.compute_size(-0.5, 1000.0), 0.0)

    def test_conviction_exactly_1(self):
        sizer = self._make_sizer(max_order_usd=10000.0)
        # 1.0 falls in Extreme tier (0.95-1.01)
        size = sizer.compute_size(1.0, 1000.0)
        self.assertAlmostEqual(size, 1000.0 * 0.45 * 1.6, places=2)

    def test_very_large_bankroll(self):
        sizer = self._make_sizer(max_order_usd=50.0)
        # Even $1M bankroll is capped at max_order
        size = sizer.compute_size(0.85, 1_000_000.0)
        self.assertEqual(size, 50.0)


# ============================================================================
# 7. CONFIG VALIDATION (5 tests)
# ============================================================================

class TestConfigValidation(TestBase):
    """Test configuration validation."""

    def test_valid_defaults(self):
        config = SizerConfig()
        config.validate()  # Should not raise

    def test_small_pct_gt_full_pct(self):
        config = SizerConfig(small_bankroll_budget_pct=0.50, per_market_budget_pct=0.25)
        with self.assertRaises(ValueError):
            config.validate()

    def test_bankroll_caps_inverted(self):
        config = SizerConfig(small_bankroll_cap=500.0, mid_bankroll_cap=200.0)
        with self.assertRaises(ValueError):
            config.validate()

    def test_min_order_gt_max_order(self):
        config = SizerConfig(min_order_usd=100.0, max_order_usd=50.0)
        with self.assertRaises(ValueError):
            config.validate()

    def test_negative_min_order(self):
        config = SizerConfig(min_order_usd=-1.0)
        with self.assertRaises(ValueError):
            config.validate()


# ============================================================================
# 8. SIZING INFO (4 tests)
# ============================================================================

class TestSizingInfo(TestBase):
    """Test get_sizing_info() output for dashboard/logging."""

    def test_info_contains_all_fields(self):
        sizer = self._make_sizer()
        info = sizer.get_sizing_info(0.85, 500.0)
        expected_keys = {
            "conviction", "conviction_tier", "conviction_mult", "capped_mult",
            "was_capped", "bankroll", "bankroll_tier", "base_pct",
            "drawdown_mult", "final_size",
        }
        self.assertEqual(set(info.keys()), expected_keys)

    def test_info_small_bankroll_shows_capped(self):
        sizer = self._make_sizer()
        info = sizer.get_sizing_info(0.97, 100.0)
        self.assertTrue(info["was_capped"])
        self.assertEqual(info["conviction_mult"], 1.6)
        self.assertEqual(info["capped_mult"], 1.0)
        self.assertEqual(info["bankroll_tier"], "Small")

    def test_info_full_bankroll_not_capped(self):
        sizer = self._make_sizer()
        info = sizer.get_sizing_info(0.85, 600.0)
        self.assertFalse(info["was_capped"])
        self.assertEqual(info["bankroll_tier"], "Full")

    def test_info_tier_labels(self):
        sizer = self._make_sizer()
        self.assertEqual(sizer.get_sizing_info(0.65, 500.0)["conviction_tier"], "Marginal")
        self.assertEqual(sizer.get_sizing_info(0.75, 500.0)["conviction_tier"], "Standard")
        self.assertEqual(sizer.get_sizing_info(0.85, 500.0)["conviction_tier"], "High")
        self.assertEqual(sizer.get_sizing_info(0.92, 500.0)["conviction_tier"], "Very High")
        self.assertEqual(sizer.get_sizing_info(0.97, 500.0)["conviction_tier"], "Extreme")


# ============================================================================
# 9. REALISTIC SCENARIOS (7 tests)
# ============================================================================

class TestRealisticScenarios(TestBase):
    """Test real-world trading scenarios at $50 and $100 bankrolls."""

    def test_50_bankroll_green_high_conviction(self):
        """$50, GREEN, high conviction → conservative bet."""
        sizer = self._make_sizer()
        size = sizer.compute_size(0.85, 50.0, drawdown_mult=1.0)
        # 50 * 0.25 * 1.0 (capped from 1.0) = 12.50
        self.assertEqual(size, 12.50)

    def test_50_bankroll_green_marginal(self):
        """$50, GREEN, marginal conviction → tiny bet."""
        sizer = self._make_sizer()
        size = sizer.compute_size(0.65, 50.0, drawdown_mult=1.0)
        # 50 * 0.25 * 0.5 = 6.25
        self.assertEqual(size, 6.25)

    def test_50_bankroll_yellow_high(self):
        """$50, YELLOW drawdown, high conviction."""
        sizer = self._make_sizer()
        size = sizer.compute_size(0.85, 42.50, drawdown_mult=0.5)
        # 42.50 * 0.25 * 1.0 * 0.5 = 5.31
        self.assertEqual(size, 5.31)

    def test_100_bankroll_green_high(self):
        """$100, GREEN, high conviction."""
        sizer = self._make_sizer()
        size = sizer.compute_size(0.85, 100.0, drawdown_mult=1.0)
        # 100 * 0.25 * 1.0 = 25.0
        self.assertEqual(size, 25.0)

    def test_100_bankroll_green_extreme_capped(self):
        """$100, GREEN, extreme conviction — capped at 1.0x."""
        sizer = self._make_sizer()
        size = sizer.compute_size(0.97, 100.0, drawdown_mult=1.0)
        # 100 * 0.25 * 1.0 (capped from 1.6) = 25.0
        self.assertEqual(size, 25.0)

    def test_100_bankroll_orange_marginal(self):
        """$100, ORANGE, marginal — maximum compression."""
        sizer = self._make_sizer()
        size = sizer.compute_size(0.65, 75.0, drawdown_mult=0.25)
        # 75 * 0.25 * 0.5 * 0.25 = 2.34
        self.assertEqual(size, 2.34)

    def test_500_bankroll_unlocks_sizing_up(self):
        """$500+, extreme conviction gets full 1.6x."""
        sizer = self._make_sizer()
        size = sizer.compute_size(0.97, 500.0, drawdown_mult=1.0)
        # 500 * 0.45 * 1.6 = 360 → capped at 50
        self.assertEqual(size, 50.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
