"""
Tests for core/early_exit.py
=============================
Covers: TP/SL/trail threshold computation, conviction scaling, fee awareness,
time decay, evaluation priority, edge cases, config validation, lifecycle.

Run with: pytest tests/test_early_exit.py -v
"""

import time
import pytest

from core.early_exit import (
    EarlyExitConfig,
    EarlyExitManager,
    TrackedPosition,
    ExitSignal,
    _fee,
    _round_trip_fee,
    _conviction_multipliers,
)


# ─── Fixtures ─────────────────────────────────────────────────────────────────

def default_config(**overrides) -> EarlyExitConfig:
    """Return a default EarlyExitConfig with optional param overrides."""
    base = dict(
        early_exit_enabled=True,
        poll_interval_secs=5.0,
        min_hold_secs=30.0,
        tp_enabled=True,
        tp_offset=0.10,
        tp_min_net_profit=0.02,
        tp_conviction_scale=True,
        sl_enabled=True,
        sl_offset=0.08,
        sl_time_decay=True,
        sl_time_decay_mult=0.5,
        sl_time_decay_window_secs=60.0,
        sl_min_price=0.10,
        trail_enabled=True,
        trail_offset=0.06,
        trail_activation=0.04,
        trail_tighten_near_close=True,
        trail_tighten_mult=0.6,
        trail_tighten_window_secs=60.0,
    )
    base.update(overrides)
    return EarlyExitConfig(**base)


def make_manager(**config_overrides) -> EarlyExitManager:
    return EarlyExitManager(default_config(**config_overrides))


def register_pos(
    mgr: EarlyExitManager,
    pos_id: str = "pos_001",
    entry_price: float = 0.53,
    conviction: float = 0.75,
    token_id: str = "token_up_001",
    side: str = "UP",
    secs_until_close: int = 600,
    shares: float = 5.0,
) -> TrackedPosition:
    market_close_ts = int(time.time()) + secs_until_close
    return mgr.register_position(
        position_id=pos_id,
        entry_price=entry_price,
        conviction=conviction,
        token_id=token_id,
        side=side,
        market_close_ts=market_close_ts,
        shares=shares,
    )


# ─── Fee Helpers ──────────────────────────────────────────────────────────────

class TestFeeHelpers:
    def test_fee_at_50_cents(self):
        """Fee peaks at p=0.50: 0.50 * 0.50 * 0.0625 = 0.015625"""
        assert abs(_fee(0.50) - 0.015625) < 1e-8

    def test_fee_at_zero(self):
        assert _fee(0.0) == 0.0

    def test_fee_at_one(self):
        assert _fee(1.0) == 0.0

    def test_fee_symmetric(self):
        """fee(p) == fee(1-p) by symmetry"""
        assert abs(_fee(0.30) - _fee(0.70)) < 1e-10

    def test_round_trip_fee(self):
        buy = _fee(0.53)
        sell = _fee(0.60)
        assert abs(_round_trip_fee(0.53, 0.60) - (buy + sell)) < 1e-10

    def test_round_trip_fee_nonzero(self):
        assert _round_trip_fee(0.50, 0.60) > 0.0


# ─── Conviction Multipliers ───────────────────────────────────────────────────

class TestConvictionMultipliers:
    def test_marginal_tier(self):
        tp_m, trail_m = _conviction_multipliers(0.65)
        assert tp_m == 0.7
        assert trail_m == 0.8

    def test_standard_tier(self):
        tp_m, trail_m = _conviction_multipliers(0.75)
        assert tp_m == 1.0
        assert trail_m == 1.0

    def test_high_tier(self):
        tp_m, trail_m = _conviction_multipliers(0.85)
        assert tp_m == 1.2
        assert trail_m == 1.1

    def test_very_high_tier(self):
        tp_m, trail_m = _conviction_multipliers(0.92)
        assert tp_m == 1.5
        assert trail_m == 1.3

    def test_extreme_tier(self):
        tp_m, trail_m = _conviction_multipliers(0.97)
        assert tp_m == 2.0
        assert trail_m == 1.5

    def test_boundary_0_90(self):
        """0.90 is Very High, not High"""
        tp_m, _ = _conviction_multipliers(0.90)
        assert tp_m == 1.5

    def test_boundary_0_95(self):
        """0.95 is Extreme, not Very High"""
        tp_m, _ = _conviction_multipliers(0.95)
        assert tp_m == 2.0

    def test_boundary_0_70(self):
        """0.70 is Standard, not Marginal"""
        tp_m, _ = _conviction_multipliers(0.70)
        assert tp_m == 1.0


# ─── Config Validation ────────────────────────────────────────────────────────

class TestConfigValidation:
    def test_valid_config(self):
        cfg = default_config()
        assert cfg.early_exit_enabled is True

    def test_invalid_poll_interval_low(self):
        with pytest.raises(ValueError, match="poll_interval_secs"):
            EarlyExitConfig(poll_interval_secs=2.0)

    def test_invalid_poll_interval_high(self):
        with pytest.raises(ValueError, match="poll_interval_secs"):
            EarlyExitConfig(poll_interval_secs=20.0)

    def test_invalid_min_hold_secs(self):
        with pytest.raises(ValueError, match="min_hold_secs"):
            EarlyExitConfig(min_hold_secs=-1.0)

    def test_invalid_tp_offset_low(self):
        with pytest.raises(ValueError, match="tp_offset"):
            EarlyExitConfig(tp_offset=0.04)

    def test_invalid_tp_offset_high(self):
        with pytest.raises(ValueError, match="tp_offset"):
            EarlyExitConfig(tp_offset=0.30)

    def test_invalid_sl_offset_low(self):
        with pytest.raises(ValueError, match="sl_offset"):
            EarlyExitConfig(sl_offset=0.02)

    def test_invalid_trail_offset_low(self):
        with pytest.raises(ValueError, match="trail_offset"):
            EarlyExitConfig(trail_offset=0.01)

    def test_invalid_trail_activation(self):
        with pytest.raises(ValueError, match="trail_activation"):
            EarlyExitConfig(trail_activation=0.01)

    def test_sl_min_price_validation(self):
        with pytest.raises(ValueError, match="sl_min_price"):
            EarlyExitConfig(sl_min_price=0.01)


# ─── TP Threshold Computation ────────────────────────────────────────────────

class TestTPComputation:
    def test_tp_standard_conviction(self):
        """Standard tier (0.75): TP = entry + offset * 1.0"""
        mgr = make_manager(tp_offset=0.10, tp_conviction_scale=True)
        pos = register_pos(mgr, entry_price=0.53, conviction=0.75)
        assert abs(pos.tp_price - 0.63) < 0.001

    def test_tp_marginal_conviction(self):
        """Marginal tier (0.65): TP = entry + offset * 0.7"""
        mgr = make_manager(tp_offset=0.10, tp_conviction_scale=True)
        pos = register_pos(mgr, entry_price=0.53, conviction=0.65)
        expected = 0.53 + 0.10 * 0.7
        assert abs(pos.tp_price - expected) < 0.001

    def test_tp_extreme_conviction(self):
        """Extreme tier (0.97): TP = entry + offset * 2.0"""
        mgr = make_manager(tp_offset=0.10, tp_conviction_scale=True)
        pos = register_pos(mgr, entry_price=0.53, conviction=0.97)
        expected = 0.53 + 0.10 * 2.0
        assert abs(pos.tp_price - expected) < 0.01

    def test_tp_no_conviction_scale(self):
        """With scaling disabled, all convictions use base offset"""
        mgr = make_manager(tp_offset=0.10, tp_conviction_scale=False)
        pos1 = register_pos(mgr, pos_id="p1", entry_price=0.53, conviction=0.65)
        pos2 = register_pos(mgr, pos_id="p2", entry_price=0.53, conviction=0.95)
        assert abs(pos1.tp_price - pos2.tp_price) < 0.001

    def test_tp_min_net_profit_enforced(self):
        """TP must net at least tp_min_net_profit after round-trip fees"""
        mgr = make_manager(tp_offset=0.10, tp_min_net_profit=0.02)
        pos = register_pos(mgr, entry_price=0.53, conviction=0.75)
        rt_fee = _round_trip_fee(pos.entry_price, pos.tp_price)
        net = pos.tp_price - pos.entry_price - rt_fee
        assert net >= 0.02 - 1e-6

    def test_tp_disabled_returns_zero(self):
        mgr = make_manager(tp_enabled=False)
        pos = register_pos(mgr, entry_price=0.53)
        assert pos.tp_price == 0.0

    def test_tp_capped_at_099(self):
        """TP never exceeds 0.99"""
        mgr = make_manager(tp_offset=0.25, tp_conviction_scale=False)
        pos = register_pos(mgr, entry_price=0.80, conviction=0.97)
        assert pos.tp_price <= 0.99

    def test_tp_increases_with_conviction(self):
        """Higher conviction → wider TP"""
        mgr = make_manager(tp_offset=0.10, tp_conviction_scale=True)
        pos_low = register_pos(mgr, pos_id="pl", entry_price=0.53, conviction=0.65)
        pos_high = register_pos(mgr, pos_id="ph", entry_price=0.53, conviction=0.92)
        assert pos_high.tp_price > pos_low.tp_price


# ─── SL Threshold Computation ────────────────────────────────────────────────

class TestSLComputation:
    def test_sl_standard(self):
        """SL = entry - sl_offset"""
        mgr = make_manager(sl_offset=0.08)
        pos = register_pos(mgr, entry_price=0.53)
        assert abs(pos.sl_price - (0.53 - 0.08)) < 0.001

    def test_sl_min_price_floor(self):
        """SL never goes below sl_min_price"""
        mgr = make_manager(sl_offset=0.08, sl_min_price=0.10)
        pos = register_pos(mgr, entry_price=0.15)
        assert pos.sl_price >= 0.10

    def test_sl_does_not_scale_with_conviction(self):
        """SL is fixed regardless of conviction"""
        mgr = make_manager(sl_offset=0.08)
        pos1 = register_pos(mgr, pos_id="p1", entry_price=0.53, conviction=0.65)
        pos2 = register_pos(mgr, pos_id="p2", entry_price=0.53, conviction=0.95)
        assert abs(pos1.sl_price - pos2.sl_price) < 0.001

    def test_sl_disabled_returns_zero(self):
        mgr = make_manager(sl_enabled=False)
        pos = register_pos(mgr, entry_price=0.53)
        assert pos.sl_price == 0.0

    def test_sl_below_entry(self):
        """SL must be below entry price"""
        mgr = make_manager(sl_offset=0.08)
        pos = register_pos(mgr, entry_price=0.53)
        assert pos.sl_price < pos.entry_price


# ─── Trailing Stop Computation ───────────────────────────────────────────────

class TestTrailComputation:
    def test_trail_offset_standard(self):
        """Standard tier: trail offset = base * 1.0"""
        mgr = make_manager(trail_offset=0.06, tp_conviction_scale=True)
        pos = register_pos(mgr, conviction=0.75)
        assert abs(pos.trail_offset - 0.06) < 0.001

    def test_trail_offset_scaled_marginal(self):
        """Marginal tier: trail offset = base * 0.8"""
        mgr = make_manager(trail_offset=0.06, tp_conviction_scale=True)
        pos = register_pos(mgr, conviction=0.65)
        assert abs(pos.trail_offset - 0.06 * 0.8) < 0.001

    def test_trail_activation_price(self):
        """Trail activation = entry + trail_activation"""
        mgr = make_manager(trail_activation=0.04)
        pos = register_pos(mgr, entry_price=0.53)
        assert abs(pos.trail_activation_price - 0.57) < 0.001

    def test_trail_not_active_initially(self):
        mgr = make_manager()
        pos = register_pos(mgr)
        assert pos.trail_active is False

    def test_trail_disabled_returns_zero_offset(self):
        mgr = make_manager(trail_enabled=False)
        pos = register_pos(mgr)
        assert pos.trail_offset == 0.0


# ─── Min Hold Time ────────────────────────────────────────────────────────────

class TestMinHoldTime:
    def test_no_exit_before_min_hold(self):
        """Position registered <30s ago should not trigger any exit"""
        mgr = make_manager(min_hold_secs=30.0)
        pos = register_pos(mgr, entry_price=0.53)
        # Set a price well above TP
        signals = mgr.check_exits({pos.token_id: 0.99})
        assert len(signals) == 0

    def test_exit_after_min_hold(self):
        """After min hold time, TP should trigger"""
        mgr = make_manager(min_hold_secs=30.0)
        pos = register_pos(mgr, entry_price=0.53, conviction=0.75)
        # Fake registration time to be 60s ago
        mgr._positions[pos.position_id].registered_at = time.time() - 60
        signals = mgr.check_exits({pos.token_id: 0.99})
        assert len(signals) == 1
        assert signals[0].exit_type == "TP"


# ─── Evaluation Priority ─────────────────────────────────────────────────────

class TestEvaluationPriority:
    def setup_method(self):
        self.mgr = make_manager(min_hold_secs=0.0)
        self.pos = register_pos(self.mgr, entry_price=0.53, conviction=0.75)
        # Force min hold bypass
        self.mgr._positions[self.pos.position_id].registered_at = time.time() - 100

    def test_tp_checked_before_sl(self):
        """If price satisfies both TP (above) and is somehow weird, TP fires first"""
        # TP fires when bid >= tp_price; SL fires when bid <= sl_price
        # These are mutually exclusive in normal operation.
        # Test that TP fires and SL doesn't when bid is at TP level
        bid = self.pos.tp_price
        signals = self.mgr.check_exits({self.pos.token_id: bid})
        assert len(signals) == 1
        assert signals[0].exit_type == "TP"

    def test_sl_fires_when_price_drops(self):
        bid = self.pos.sl_price  # exactly at SL
        signals = self.mgr.check_exits({self.pos.token_id: bid})
        assert len(signals) == 1
        assert signals[0].exit_type == "SL"

    def test_trail_activates_then_triggers(self):
        """Trail activates at activation_price, then triggers on pullback"""
        # Push price above activation
        activation = self.pos.trail_activation_price
        self.mgr.check_exits({self.pos.token_id: activation + 0.01})

        # Confirm activated
        pos_state = self.mgr._positions[self.pos.position_id]
        assert pos_state.trail_active is True

        # Drive price to new peak
        self.mgr.check_exits({self.pos.token_id: activation + 0.05})
        peak = pos_state.trail_peak

        # Pull back below trail trigger
        pullback = peak - pos_state.trail_offset - 0.001
        signals = self.mgr.check_exits({self.pos.token_id: pullback})
        assert len(signals) == 1
        assert signals[0].exit_type == "TRAIL"

    def test_only_one_signal_per_position(self):
        """A position cannot emit two exit signals in the same tick"""
        # Force price that satisfies TP
        signals = self.mgr.check_exits({self.pos.token_id: 0.99})
        assert len(signals) <= 1

    def test_tp_before_trail(self):
        """TP takes priority over an active trailing stop"""
        # Activate trail
        activation = self.pos.trail_activation_price
        self.mgr.check_exits({self.pos.token_id: activation + 0.01})

        # Now price hits TP
        signals = self.mgr.check_exits({self.pos.token_id: self.pos.tp_price + 0.01})
        assert len(signals) == 1
        assert signals[0].exit_type == "TP"


# ─── Time Decay (SL + Trail) ─────────────────────────────────────────────────

class TestTimeDecay:
    def test_sl_tightens_near_close(self):
        """Within final 60s, SL should be tighter than base"""
        mgr = make_manager(
            sl_offset=0.08,
            sl_time_decay=True,
            sl_time_decay_mult=0.5,
            sl_time_decay_window_secs=60.0,
        )
        pos = register_pos(mgr, entry_price=0.53, secs_until_close=30)
        effective_sl = mgr._effective_sl(pos)
        base_sl = 0.53 - 0.08
        tightened_sl = 0.53 - (0.08 * 0.5)
        assert abs(effective_sl - tightened_sl) < 0.001
        assert effective_sl > base_sl  # Tighter = higher price = closer to entry

    def test_sl_normal_far_from_close(self):
        """Far from close, SL uses base offset"""
        mgr = make_manager(sl_offset=0.08, sl_time_decay=True)
        pos = register_pos(mgr, entry_price=0.53, secs_until_close=300)
        effective_sl = mgr._effective_sl(pos)
        assert abs(effective_sl - (0.53 - 0.08)) < 0.001

    def test_trail_tightens_near_close(self):
        """Trail offset should shrink near market close"""
        mgr = make_manager(
            trail_offset=0.06,
            trail_tighten_near_close=True,
            trail_tighten_mult=0.6,
            trail_tighten_window_secs=60.0,
        )
        pos = register_pos(mgr, entry_price=0.53, secs_until_close=30)
        eff_trail = mgr._effective_trail_offset(pos)
        assert abs(eff_trail - 0.06 * 0.6) < 0.001

    def test_trail_normal_far_from_close(self):
        mgr = make_manager(trail_offset=0.06, trail_tighten_near_close=True)
        pos = register_pos(mgr, entry_price=0.53, secs_until_close=300)
        eff_trail = mgr._effective_trail_offset(pos)
        assert abs(eff_trail - 0.06) < 0.001

    def test_sl_no_decay_disabled(self):
        """When sl_time_decay=False, SL doesn't tighten near close"""
        mgr = make_manager(sl_offset=0.08, sl_time_decay=False)
        pos = register_pos(mgr, entry_price=0.53, secs_until_close=10)
        effective_sl = mgr._effective_sl(pos)
        assert abs(effective_sl - (0.53 - 0.08)) < 0.001


# ─── Trail Peak Tracking ─────────────────────────────────────────────────────

class TestTrailPeakTracking:
    def setup_method(self):
        self.mgr = make_manager(
            min_hold_secs=0.0,
            trail_offset=0.06,
            trail_activation=0.04,
        )
        self.pos_obj = register_pos(
            self.mgr, entry_price=0.64, conviction=0.75, secs_until_close=600
        )
        # Force past hold time
        self.mgr._positions[self.pos_obj.position_id].registered_at = time.time() - 100

    def test_trail_not_active_below_activation(self):
        activation = self.pos_obj.trail_activation_price
        self.mgr.check_exits({self.pos_obj.token_id: activation - 0.01})
        pos = self.mgr._positions[self.pos_obj.position_id]
        assert pos.trail_active is False

    def test_trail_activates_at_threshold(self):
        activation = self.pos_obj.trail_activation_price
        self.mgr.check_exits({self.pos_obj.token_id: activation})
        pos = self.mgr._positions[self.pos_obj.position_id]
        assert pos.trail_active is True

    def test_trail_peak_updates(self):
        activation = self.pos_obj.trail_activation_price + 0.01
        self.mgr.check_exits({self.pos_obj.token_id: activation})
        self.mgr.check_exits({self.pos_obj.token_id: activation + 0.03})
        pos = self.mgr._positions[self.pos_obj.position_id]
        assert abs(pos.trail_peak - (activation + 0.03)) < 0.001

    def test_trail_peak_does_not_go_back(self):
        """Peak only moves up, never down"""
        activation = self.pos_obj.trail_activation_price + 0.01
        self.mgr.check_exits({self.pos_obj.token_id: activation + 0.05})
        peak_before = self.mgr._positions[self.pos_obj.position_id].trail_peak
        self.mgr.check_exits({self.pos_obj.token_id: activation + 0.02})
        peak_after = self.mgr._positions[self.pos_obj.position_id].trail_peak
        assert peak_after == peak_before


# ─── Edge Cases ───────────────────────────────────────────────────────────────

class TestEdgeCases:
    def test_zero_bid_no_signal(self):
        """Zero bid price should not trigger any exits"""
        mgr = make_manager(min_hold_secs=0.0)
        pos = register_pos(mgr, entry_price=0.53)
        mgr._positions[pos.position_id].registered_at = time.time() - 100
        signals = mgr.check_exits({pos.token_id: 0.0})
        assert len(signals) == 0

    def test_invalid_bid_above_1_no_signal(self):
        mgr = make_manager(min_hold_secs=0.0)
        pos = register_pos(mgr, entry_price=0.53)
        mgr._positions[pos.position_id].registered_at = time.time() - 100
        signals = mgr.check_exits({pos.token_id: 1.0})
        assert len(signals) == 0

    def test_price_at_exact_tp_triggers(self):
        """Exact TP price should trigger"""
        mgr = make_manager(min_hold_secs=0.0, tp_conviction_scale=False, tp_offset=0.10)
        pos = register_pos(mgr, entry_price=0.50, conviction=0.75)
        mgr._positions[pos.position_id].registered_at = time.time() - 100
        signals = mgr.check_exits({pos.token_id: pos.tp_price})
        assert len(signals) == 1
        assert signals[0].exit_type == "TP"

    def test_price_at_exact_sl_triggers(self):
        """Exact SL price should trigger"""
        mgr = make_manager(min_hold_secs=0.0, sl_offset=0.08, sl_time_decay=False)
        pos = register_pos(mgr, entry_price=0.53, secs_until_close=300)
        mgr._positions[pos.position_id].registered_at = time.time() - 100
        signals = mgr.check_exits({pos.token_id: pos.sl_price})
        assert len(signals) == 1
        assert signals[0].exit_type == "SL"

    def test_already_exited_position_no_signal(self):
        """An exited position should not emit further signals"""
        mgr = make_manager(min_hold_secs=0.0)
        pos = register_pos(mgr, entry_price=0.53)
        mgr._positions[pos.position_id].registered_at = time.time() - 100
        mgr._positions[pos.position_id].exited = True
        signals = mgr.check_exits({pos.token_id: 0.99})
        assert len(signals) == 0

    def test_no_price_for_token_no_signal(self):
        """Missing token price should not crash or signal"""
        mgr = make_manager(min_hold_secs=0.0)
        pos = register_pos(mgr, entry_price=0.53)
        mgr._positions[pos.position_id].registered_at = time.time() - 100
        signals = mgr.check_exits({})  # empty prices
        assert len(signals) == 0

    def test_multiple_positions_tracked(self):
        """Multiple positions can be tracked simultaneously"""
        mgr = make_manager(min_hold_secs=0.0)
        p1 = register_pos(mgr, pos_id="p1", token_id="t1", entry_price=0.53)
        p2 = register_pos(mgr, pos_id="p2", token_id="t2", entry_price=0.60)
        mgr._positions["p1"].registered_at = time.time() - 100
        mgr._positions["p2"].registered_at = time.time() - 100
        assert mgr.active_count() == 2

    def test_sl_min_price_prevents_very_low_sl(self):
        mgr = make_manager(sl_offset=0.08, sl_min_price=0.10)
        pos = register_pos(mgr, entry_price=0.12)
        assert pos.sl_price >= 0.10

    def test_early_exit_disabled_returns_none(self):
        mgr = make_manager(early_exit_enabled=False)
        result = mgr.register_position(
            position_id="p1",
            entry_price=0.53,
            conviction=0.75,
            token_id="t1",
            side="UP",
            market_close_ts=int(time.time()) + 600,
            shares=5.0,
        )
        assert result is None


# ─── Position Lifecycle ───────────────────────────────────────────────────────

class TestPositionLifecycle:
    def test_register_returns_tracked_position(self):
        mgr = make_manager()
        pos = register_pos(mgr)
        assert pos is not None
        assert isinstance(pos, TrackedPosition)

    def test_remove_position(self):
        mgr = make_manager()
        register_pos(mgr, pos_id="p1")
        assert "p1" in mgr.tracked_position_ids()
        mgr.remove_position("p1")
        assert "p1" not in mgr.tracked_position_ids()

    def test_remove_nonexistent_position_no_error(self):
        mgr = make_manager()
        mgr.remove_position("does_not_exist")  # Should not raise

    def test_mark_exited(self):
        mgr = make_manager()
        pos = register_pos(mgr, pos_id="p1")
        mgr.mark_exited("p1", "TP")
        pos_state = mgr.get_position("p1")
        assert pos_state.exited is True
        assert pos_state.exit_type == "TP"

    def test_active_count_decrements_on_exit(self):
        mgr = make_manager(min_hold_secs=0.0)
        pos = register_pos(mgr)
        mgr._positions[pos.position_id].registered_at = time.time() - 100
        assert mgr.active_count() == 1
        mgr.mark_exited(pos.position_id, "SL")
        assert mgr.active_count() == 0

    def test_get_status_returns_all_positions(self):
        mgr = make_manager()
        register_pos(mgr, pos_id="p1", token_id="t1")
        register_pos(mgr, pos_id="p2", token_id="t2")
        status = mgr.get_status()
        assert len(status) == 2

    def test_get_status_includes_thresholds(self):
        mgr = make_manager()
        pos = register_pos(mgr, entry_price=0.53)
        status = mgr.get_status()
        assert len(status) == 1
        s = status[0]
        assert "tp_price" in s
        assert "sl_price" in s
        assert "trail_active" in s
        assert s["tp_price"] > 0
        assert s["sl_price"] > 0


# ─── Integration: Full Lifecycle ─────────────────────────────────────────────

class TestIntegrationLifecycle:
    def test_full_tp_lifecycle(self):
        """Register → poll (no trigger) → poll (TP hits) → position exited"""
        mgr = make_manager(min_hold_secs=0.0, tp_conviction_scale=False, tp_offset=0.10)
        pos = register_pos(mgr, entry_price=0.53, conviction=0.75)
        mgr._positions[pos.position_id].registered_at = time.time() - 100

        # Below TP — no signal
        signals = mgr.check_exits({pos.token_id: 0.60})
        assert len(signals) == 0

        # At TP
        signals = mgr.check_exits({pos.token_id: pos.tp_price})
        assert len(signals) == 1
        assert signals[0].exit_type == "TP"

        # Exited — no further signals
        signals = mgr.check_exits({pos.token_id: 0.99})
        assert len(signals) == 0

    def test_full_sl_lifecycle(self):
        """Register → price drops → SL fires → no further signals"""
        mgr = make_manager(min_hold_secs=0.0, sl_offset=0.08, sl_time_decay=False)
        pos = register_pos(mgr, entry_price=0.53, secs_until_close=300)
        mgr._positions[pos.position_id].registered_at = time.time() - 100

        # Above SL — no signal
        signals = mgr.check_exits({pos.token_id: 0.50})
        assert len(signals) == 0

        # At SL
        signals = mgr.check_exits({pos.token_id: pos.sl_price})
        assert len(signals) == 1
        assert signals[0].exit_type == "SL"

        # Already exited
        signals = mgr.check_exits({pos.token_id: 0.10})
        assert len(signals) == 0

    def test_full_trail_lifecycle(self):
        """Register → price runs → trail activates → pullback → TRAIL fires"""
        mgr = make_manager(
            min_hold_secs=0.0,
            trail_offset=0.06,
            trail_activation=0.04,
            trail_tighten_near_close=False,
        )
        pos = register_pos(mgr, entry_price=0.64, conviction=0.75, secs_until_close=600)
        mgr._positions[pos.position_id].registered_at = time.time() - 100

        # Below activation — trail inactive
        mgr.check_exits({pos.token_id: 0.66})
        assert not mgr._positions[pos.position_id].trail_active

        # At activation (0.64 + 0.04 = 0.68)
        mgr.check_exits({pos.token_id: 0.68})
        assert mgr._positions[pos.position_id].trail_active

        # Drive to peak
        mgr.check_exits({pos.token_id: 0.72})
        peak = mgr._positions[pos.position_id].trail_peak
        assert abs(peak - 0.72) < 0.001

        # Pullback to 0.72 - 0.06 = 0.66 → TRAIL fires
        signals = mgr.check_exits({pos.token_id: 0.66})
        assert len(signals) == 1
        assert signals[0].exit_type == "TRAIL"

    def test_resolution_cleanup_removes_position(self):
        """After resolution, remove_position cleans up tracking"""
        mgr = make_manager()
        pos = register_pos(mgr, pos_id="p1")
        assert "p1" in mgr.tracked_position_ids()
        mgr.remove_position("p1")
        assert "p1" not in mgr.tracked_position_ids()

    def test_exit_signal_contains_correct_data(self):
        """ExitSignal fields should match position data"""
        mgr = make_manager(min_hold_secs=0.0, tp_conviction_scale=False, tp_offset=0.10)
        pos = register_pos(mgr, entry_price=0.53, conviction=0.75, shares=4.9)
        mgr._positions[pos.position_id].registered_at = time.time() - 100
        signals = mgr.check_exits({pos.token_id: pos.tp_price})
        assert len(signals) == 1
        sig = signals[0]
        assert sig.position_id == pos.position_id
        assert sig.entry_price == pos.entry_price
        assert sig.shares == pos.shares
        assert sig.token_id == pos.token_id
        assert sig.conviction == pos.conviction
        assert sig.current_bid >= pos.tp_price
