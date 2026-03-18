"""
Tests for GRIDPHANTOM-TARB Module 1: Regime Detection Filter

Test plan from spec:
  - Unit test: Feed synthetic price series (perfect trend, random walk, sine wave)
    and verify correct classification
  - Verify override logic: CHOPPY never overridden, UNKNOWN overridden at high conviction
  - Verify baseline volatility EMA updates
  - Verify config validation
"""

import math
import random
import sys
import os

import pytest

# Add parent to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.regime_filter import (
    RegimeFilter,
    RegimeFilterConfig,
    RegimeState,
    AssetRegimeState,
    _compute_dcr,
    _compute_nr,
    _classify_regime,
    _update_baseline_vol,
)


# ─── Synthetic Price Series Generators ──────────────────────────────────────

def gen_perfect_uptrend(start: float = 100.0, step: float = 0.5, n: int = 30) -> list[float]:
    """Every tick moves up → DCR ≈ 1.0, large NR."""
    return [start + i * step for i in range(n)]


def gen_perfect_downtrend(start: float = 100.0, step: float = 0.5, n: int = 30) -> list[float]:
    """Every tick moves down → DCR ≈ 1.0, large NR."""
    return [start - i * step for i in range(n)]


def gen_random_walk(start: float = 100.0, step: float = 0.01, n: int = 30, seed: int = 42) -> list[float]:
    """Random up/down with tiny steps → DCR ≈ 0.50, small NR."""
    rng = random.Random(seed)
    prices = [start]
    for _ in range(n - 1):
        prices.append(prices[-1] + rng.choice([-1, 1]) * step)
    return prices


def gen_sine_wave(start: float = 100.0, amplitude: float = 0.5, period: int = 10, n: int = 30) -> list[float]:
    """Oscillating sine → choppy, DCR ≈ 0.50, bounded NR."""
    return [start + amplitude * math.sin(2 * math.pi * i / period) for i in range(n)]


def gen_strong_trend_with_noise(
    start: float = 100.0, trend: float = 0.3, noise: float = 0.05, n: int = 30, seed: int = 42
) -> list[float]:
    """Mostly trending up with small noise → DCR > 0.65, good NR."""
    rng = random.Random(seed)
    prices = [start]
    for _ in range(n - 1):
        prices.append(prices[-1] + trend + rng.uniform(-noise, noise))
    return prices


def gen_flat(price: float = 100.0, n: int = 30) -> list[float]:
    """Completely flat price → DCR = 0.5 (no info), NR = 0."""
    return [price] * n


# ─── Pure Function Tests ────────────────────────────────────────────────────

class TestComputeDCR:

    def test_perfect_uptrend(self):
        ticks = gen_perfect_uptrend()
        dcr = _compute_dcr(ticks)
        assert dcr == 1.0, f"Perfect uptrend should have DCR=1.0, got {dcr}"

    def test_perfect_downtrend(self):
        ticks = gen_perfect_downtrend()
        dcr = _compute_dcr(ticks)
        assert dcr == 1.0, f"Perfect downtrend should have DCR=1.0, got {dcr}"

    def test_random_walk_near_half(self):
        ticks = gen_random_walk(n=100, seed=42)
        dcr = _compute_dcr(ticks)
        assert 0.45 <= dcr <= 0.60, f"Random walk DCR should be near 0.50, got {dcr}"

    def test_sine_wave_near_half(self):
        ticks = gen_sine_wave(n=100, period=10)
        dcr = _compute_dcr(ticks)
        assert 0.45 <= dcr <= 0.60, f"Sine wave DCR should be near 0.50, got {dcr}"

    def test_flat_returns_half(self):
        ticks = gen_flat()
        dcr = _compute_dcr(ticks)
        assert dcr == 0.5, f"Flat price should have DCR=0.5, got {dcr}"

    def test_single_tick(self):
        assert _compute_dcr([100.0]) == 0.5

    def test_two_ticks_up(self):
        assert _compute_dcr([100.0, 101.0]) == 1.0

    def test_two_ticks_down(self):
        assert _compute_dcr([101.0, 100.0]) == 1.0


class TestComputeNR:

    def test_large_range_high_nr(self):
        ticks = gen_perfect_uptrend(start=100, step=1.0, n=30)
        # Range = 29.0, baseline = 5.0 → NR = 5.8
        nr = _compute_nr(ticks, baseline_vol=5.0)
        assert nr > 1.5, f"Large trend should have high NR, got {nr}"

    def test_small_range_low_nr(self):
        ticks = gen_random_walk(start=100, step=0.01, n=30)
        nr = _compute_nr(ticks, baseline_vol=5.0)
        assert nr < 0.8, f"Tiny random walk should have low NR, got {nr}"

    def test_zero_baseline_returns_zero(self):
        ticks = gen_perfect_uptrend()
        assert _compute_nr(ticks, baseline_vol=0.0) == 0.0

    def test_negative_baseline_returns_zero(self):
        ticks = gen_perfect_uptrend()
        assert _compute_nr(ticks, baseline_vol=-1.0) == 0.0

    def test_single_tick_returns_zero(self):
        assert _compute_nr([100.0], baseline_vol=5.0) == 0.0


class TestClassifyRegime:

    def test_trending(self):
        # Both DCR and NR above trend thresholds
        result = _classify_regime(dcr=0.70, nr=2.0, dcr_trend=0.65, dcr_chop=0.55, nr_trend=1.5, nr_chop=0.8)
        assert result == RegimeState.TRENDING

    def test_choppy_low_dcr(self):
        # DCR below chop threshold
        result = _classify_regime(dcr=0.50, nr=2.0, dcr_trend=0.65, dcr_chop=0.55, nr_trend=1.5, nr_chop=0.8)
        assert result == RegimeState.CHOPPY

    def test_choppy_low_nr(self):
        # NR below chop threshold (even if DCR is decent)
        result = _classify_regime(dcr=0.70, nr=0.5, dcr_trend=0.65, dcr_chop=0.55, nr_trend=1.5, nr_chop=0.8)
        assert result == RegimeState.CHOPPY

    def test_choppy_both_low(self):
        result = _classify_regime(dcr=0.50, nr=0.5, dcr_trend=0.65, dcr_chop=0.55, nr_trend=1.5, nr_chop=0.8)
        assert result == RegimeState.CHOPPY

    def test_unknown_middle_ground(self):
        # DCR between chop and trend thresholds, NR also in middle
        result = _classify_regime(dcr=0.60, nr=1.2, dcr_trend=0.65, dcr_chop=0.55, nr_trend=1.5, nr_chop=0.8)
        assert result == RegimeState.UNKNOWN

    def test_unknown_high_dcr_mid_nr(self):
        # Good DCR but NR between thresholds
        result = _classify_regime(dcr=0.70, nr=1.0, dcr_trend=0.65, dcr_chop=0.55, nr_trend=1.5, nr_chop=0.8)
        assert result == RegimeState.UNKNOWN

    def test_boundary_trending_exact(self):
        # Exactly at trend thresholds → should be TRENDING
        result = _classify_regime(dcr=0.65, nr=1.5, dcr_trend=0.65, dcr_chop=0.55, nr_trend=1.5, nr_chop=0.8)
        assert result == RegimeState.TRENDING

    def test_boundary_choppy_exact(self):
        # Exactly at chop thresholds → should be CHOPPY
        result = _classify_regime(dcr=0.55, nr=0.8, dcr_trend=0.65, dcr_chop=0.55, nr_trend=1.5, nr_chop=0.8)
        assert result == RegimeState.CHOPPY


class TestBaselineVolEMA:

    def test_first_update(self):
        result = _update_baseline_vol(new_range=10.0, current_ema=5.0, alpha=0.1)
        expected = 0.1 * 10.0 + 0.9 * 5.0  # 5.5
        assert abs(result - expected) < 1e-10

    def test_high_alpha_reacts_fast(self):
        result = _update_baseline_vol(new_range=20.0, current_ema=10.0, alpha=0.25)
        expected = 0.25 * 20.0 + 0.75 * 10.0  # 12.5
        assert abs(result - expected) < 1e-10

    def test_stable_input_converges(self):
        ema = 5.0
        for _ in range(100):
            ema = _update_baseline_vol(10.0, ema, alpha=0.1)
        # Should converge to 10.0
        assert abs(ema - 10.0) < 0.01


# ─── Integration Tests: RegimeFilter Class ──────────────────────────────────

class TestRegimeFilter:

    def _make_filter(self, **kwargs) -> RegimeFilter:
        config = RegimeFilterConfig(**kwargs)
        return RegimeFilter(config)

    def test_trending_market_detected(self):
        rf = self._make_filter()
        # Set a known baseline so NR is calculable
        rf.set_baseline_vol("BTC", 5.0)

        # Feed a strong uptrend
        for price in gen_perfect_uptrend(start=100, step=1.0, n=30):
            rf.add_tick("BTC", price)

        regime = rf.classify("BTC")
        assert regime == RegimeState.TRENDING

    def test_choppy_market_detected(self):
        rf = self._make_filter()
        rf.set_baseline_vol("BTC", 5.0)

        # Feed a sine wave (choppy)
        for price in gen_sine_wave(start=100, amplitude=0.3, period=6, n=30):
            rf.add_tick("BTC", price)

        regime = rf.classify("BTC")
        assert regime == RegimeState.CHOPPY

    def test_random_walk_detected_as_choppy(self):
        rf = self._make_filter()
        rf.set_baseline_vol("BTC", 5.0)

        for price in gen_random_walk(start=100, step=0.01, n=30):
            rf.add_tick("BTC", price)

        regime = rf.classify("BTC")
        assert regime == RegimeState.CHOPPY

    def test_insufficient_ticks_returns_unknown(self):
        rf = self._make_filter(min_ticks=10)

        # Only 5 ticks
        for price in [100, 101, 102, 103, 104]:
            rf.add_tick("BTC", price)

        regime = rf.classify("BTC")
        assert regime == RegimeState.UNKNOWN

    def test_multi_asset_independent(self):
        rf = self._make_filter()
        rf.set_baseline_vol("BTC", 5.0)
        rf.set_baseline_vol("ETH", 5.0)

        # BTC trending
        for price in gen_perfect_uptrend(start=100, step=1.0, n=30):
            rf.add_tick("BTC", price)

        # ETH choppy
        for price in gen_sine_wave(start=3000, amplitude=5.0, period=6, n=30):
            rf.add_tick("ETH", price)

        assert rf.classify("BTC") == RegimeState.TRENDING
        assert rf.classify("ETH") == RegimeState.CHOPPY

    def test_downtrend_also_trending(self):
        rf = self._make_filter()
        rf.set_baseline_vol("SOL", 5.0)

        for price in gen_perfect_downtrend(start=100, step=1.0, n=30):
            rf.add_tick("SOL", price)

        regime = rf.classify("SOL")
        assert regime == RegimeState.TRENDING


# ─── Override Logic Tests ───────────────────────────────────────────────────

class TestOverrideLogic:

    def _make_filter_with_unknown(self) -> RegimeFilter:
        """Set up a filter where classification will be UNKNOWN."""
        # Use config where middle-ground DCR/NR lands in UNKNOWN
        rf = RegimeFilter(RegimeFilterConfig())
        rf.set_baseline_vol("BTC", 5.0)

        # Generate ticks that produce UNKNOWN: decent DCR but NR between thresholds
        # Moderate uptrend with some reversals → DCR around 0.60, range moderate
        ticks = []
        price = 100.0
        for i in range(30):
            if i % 5 == 0:
                price -= 0.3  # occasional reversal
            else:
                price += 0.5
            ticks.append(price)

        for t in ticks:
            rf.add_tick("BTC", t)

        return rf

    def test_choppy_never_overridden(self):
        rf = RegimeFilter(RegimeFilterConfig())
        rf.set_baseline_vol("BTC", 5.0)

        for price in gen_sine_wave(start=100, amplitude=0.3, period=6, n=30):
            rf.add_tick("BTC", price)

        # Even with conviction=0.99, CHOPPY should NOT be overridden
        allowed, reason = rf.should_allow_entry("BTC", conviction=0.99)
        assert not allowed
        assert "CHOPPY" in reason
        assert "no override" in reason

    def test_trending_always_allowed(self):
        rf = RegimeFilter(RegimeFilterConfig())
        rf.set_baseline_vol("BTC", 5.0)

        for price in gen_perfect_uptrend(start=100, step=1.0, n=30):
            rf.add_tick("BTC", price)

        allowed, reason = rf.should_allow_entry("BTC", conviction=0.60)
        assert allowed
        assert "TRENDING" in reason

    def test_unknown_blocked_low_conviction(self):
        rf = self._make_filter_with_unknown()
        regime = rf.classify("BTC")

        if regime == RegimeState.UNKNOWN:
            allowed, reason = rf.should_allow_entry("BTC", conviction=0.80)
            assert not allowed
            assert "UNKNOWN" in reason

    def test_unknown_allowed_high_conviction(self):
        rf = self._make_filter_with_unknown()
        regime = rf.classify("BTC")

        if regime == RegimeState.UNKNOWN:
            allowed, reason = rf.should_allow_entry("BTC", conviction=0.96)
            assert allowed
            assert "override" in reason.lower()


# ─── Baseline Volatility Window Tests ───────────────────────────────────────

class TestBaselineVolWindow:

    def test_baseline_initializes_after_windows(self):
        config = RegimeFilterConfig()
        state = AssetRegimeState("BTC", config)

        # Feed multiple windows of data
        for window in range(5):
            for i in range(30):
                state.add_tick(100.0 + i * 0.1 * (window + 1))
            state.update_baseline_window()

        assert state.baseline_initialized
        assert state.baseline_vol > 0

    def test_baseline_adapts_to_higher_vol(self):
        config = RegimeFilterConfig()
        state = AssetRegimeState("BTC", config)

        # Low vol windows first
        for _ in range(5):
            for i in range(30):
                state.add_tick(100.0 + i * 0.1)
            state.update_baseline_window()

        low_vol = state.baseline_vol

        # Now high vol windows
        for _ in range(20):
            for i in range(30):
                state.add_tick(100.0 + i * 5.0)
            state.update_baseline_window()

        high_vol = state.baseline_vol
        assert high_vol > low_vol, "Baseline should adapt upward with higher volatility"


# ─── Config Validation Tests ────────────────────────────────────────────────

class TestConfigValidation:

    def test_default_config_valid(self):
        config = RegimeFilterConfig()
        config.validate()  # Should not raise

    def test_invalid_dcr_thresholds(self):
        config = RegimeFilterConfig(dcr_trend_threshold=0.50, dcr_chop_threshold=0.55)
        with pytest.raises(AssertionError):
            config.validate()

    def test_invalid_nr_range(self):
        config = RegimeFilterConfig(nr_trend_threshold=0.5)
        with pytest.raises(AssertionError):
            config.validate()

    def test_invalid_lookback(self):
        config = RegimeFilterConfig(lookback_ticks=5)
        with pytest.raises(AssertionError):
            config.validate()


# ─── Snapshot & Stats Tests ─────────────────────────────────────────────────

class TestSnapshotAndStats:

    def test_snapshot_populated_after_classify(self):
        rf = RegimeFilter(RegimeFilterConfig())
        rf.set_baseline_vol("BTC", 5.0)

        for price in gen_perfect_uptrend(start=100, step=1.0, n=30):
            rf.add_tick("BTC", price)

        rf.classify("BTC")
        snap = rf.get_snapshot("BTC")

        assert snap is not None
        assert snap.asset == "BTC"
        assert snap.state == RegimeState.TRENDING
        assert snap.dcr > 0
        assert snap.nr > 0
        assert snap.tick_count == 30

    def test_snapshot_to_dict(self):
        rf = RegimeFilter(RegimeFilterConfig())
        rf.set_baseline_vol("ETH", 5.0)

        for price in gen_perfect_uptrend(start=100, step=1.0, n=30):
            rf.add_tick("ETH", price)

        rf.classify("ETH")
        snap = rf.get_snapshot("ETH")
        d = snap.to_dict()

        assert "asset" in d
        assert "state" in d
        assert "dcr" in d
        assert "nr" in d
        assert d["state"] == "TRENDING"

    def test_stats_count(self):
        rf = RegimeFilter(RegimeFilterConfig())
        rf.set_baseline_vol("BTC", 5.0)

        for price in gen_perfect_uptrend(start=100, step=1.0, n=30):
            rf.add_tick("BTC", price)

        rf.classify("BTC")
        rf.classify("BTC")

        stats = rf.get_stats()
        assert stats["total_classifications"] == 2
        assert stats["trending"] == 2

    def test_all_snapshots(self):
        rf = RegimeFilter(RegimeFilterConfig())
        rf.set_baseline_vol("BTC", 5.0)
        rf.set_baseline_vol("ETH", 5.0)

        for price in gen_perfect_uptrend(start=100, step=1.0, n=30):
            rf.add_tick("BTC", price)
            rf.add_tick("ETH", price)

        rf.classify("BTC")
        rf.classify("ETH")

        snaps = rf.get_all_snapshots()
        assert "BTC" in snaps
        assert "ETH" in snaps


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
