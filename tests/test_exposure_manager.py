"""
Tests for GRIDPHANTOM-TARB Module 2: Cross-Asset Exposure Cap

Test plan from spec:
  - Simulate: Feed simultaneous DOWN signals on BTC/ETH/SOL and verify
    only max_same_direction positions open
  - Edge case: Verify opposing directions (BTC UP + ETH DOWN) are NOT
    blocked by same-direction limits
  - Correlation lockout timing
  - USD exposure limits
  - Per-asset limits
  - Total position hard cap
  - Config validation
"""

import sys
import os
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.exposure_manager import (
    ExposureManager,
    ExposureConfig,
    TrackedPosition,
    LockoutEntry,
)


# ─── Helper ─────────────────────────────────────────────────────────────────

def make_mgr(**kwargs) -> ExposureManager:
    """Create an ExposureManager with custom config overrides."""
    config = ExposureConfig(**kwargs)
    return ExposureManager(config)


# ─── Basic Allow/Block Tests ────────────────────────────────────────────────

class TestBasicLimits:

    def test_first_entry_always_allowed(self):
        mgr = make_mgr()
        allowed, reason = mgr.can_enter("btc", "UP", 10.0)
        assert allowed
        assert reason == "ok"

    def test_disabled_always_allows(self):
        mgr = make_mgr(enabled=False)
        # Even after recording 10 positions, should still allow
        for i in range(10):
            mgr.record_entry(f"market_{i}", "btc", "UP", 50.0)
        allowed, reason = mgr.can_enter("btc", "UP", 50.0)
        assert allowed
        assert reason == "exposure_cap_disabled"

    def test_can_enter_without_recording_doesnt_block(self):
        """can_enter is a read-only check — it shouldn't change state."""
        mgr = make_mgr(max_total_positions=2)
        # Call can_enter many times without recording
        for _ in range(10):
            allowed, _ = mgr.can_enter("btc", "UP", 10.0)
            assert allowed


# ─── Max Same Direction Tests ───────────────────────────────────────────────

class TestMaxSameDirection:

    def test_blocks_at_limit(self):
        mgr = make_mgr(max_same_direction=3, max_total_positions=6, correlation_lockout=False)

        # Fill up 3 DOWN positions across different assets
        mgr.record_entry("btc-5m-1", "btc", "DOWN", 10.0)
        mgr.record_entry("eth-5m-1", "eth", "DOWN", 10.0)
        mgr.record_entry("sol-5m-1", "sol", "DOWN", 10.0)

        # 4th DOWN should be blocked
        allowed, reason = mgr.can_enter("btc", "DOWN", 10.0)
        assert not allowed
        assert "max_same_direction" in reason
        assert "DOWN" in reason

    def test_opposite_direction_not_blocked(self):
        """BTC UP + ETH DOWN should NOT block each other."""
        mgr = make_mgr(max_same_direction=2, max_total_positions=6, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)
        mgr.record_entry("eth-5m-1", "eth", "UP", 10.0)

        # UP is full, but DOWN should be fine
        allowed, reason = mgr.can_enter("sol", "DOWN", 10.0)
        assert allowed

        # And UP should be blocked
        allowed, reason = mgr.can_enter("sol", "UP", 10.0)
        assert not allowed

    def test_exit_frees_direction_slot(self):
        mgr = make_mgr(max_same_direction=2, max_total_positions=6, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)
        mgr.record_entry("eth-5m-1", "eth", "UP", 10.0)

        # Blocked
        allowed, _ = mgr.can_enter("sol", "UP", 10.0)
        assert not allowed

        # Exit one
        mgr.record_exit("btc-5m-1")

        # Now allowed
        allowed, reason = mgr.can_enter("sol", "UP", 10.0)
        assert allowed

    def test_simultaneous_down_on_all_assets(self):
        """Spec test: Feed simultaneous DOWN signals on BTC/ETH/SOL,
        verify only max_same_direction positions open."""
        mgr = make_mgr(max_same_direction=3, max_total_positions=6, correlation_lockout=False)

        # Simulate BTC, ETH, SOL all signaling DOWN
        assets = ["btc", "eth", "sol"]
        entered = []

        for asset in assets:
            allowed, _ = mgr.can_enter(asset, "DOWN", 15.0)
            if allowed:
                mgr.record_entry(f"{asset}-5m-down", asset, "DOWN", 15.0)
                entered.append(asset)

        assert len(entered) == 3  # All 3 should enter (limit is 3)

        # 4th attempt on any asset should be blocked
        allowed, reason = mgr.can_enter("btc", "DOWN", 15.0)
        assert not allowed
        assert "max_same_direction" in reason


# ─── Max Per Asset Tests ────────────────────────────────────────────────────

class TestMaxPerAsset:

    def test_blocks_same_asset_at_limit(self):
        mgr = make_mgr(max_per_asset=2, max_total_positions=6, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)
        mgr.record_entry("btc-15m-1", "btc", "DOWN", 10.0)

        # 3rd BTC position blocked regardless of direction
        allowed, reason = mgr.can_enter("btc", "UP", 10.0)
        assert not allowed
        assert "max_per_asset" in reason
        assert "btc" in reason

    def test_different_asset_not_blocked(self):
        mgr = make_mgr(max_per_asset=1, max_total_positions=6, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        # BTC blocked
        allowed, _ = mgr.can_enter("btc", "DOWN", 10.0)
        assert not allowed

        # ETH fine
        allowed, reason = mgr.can_enter("eth", "UP", 10.0)
        assert allowed

    def test_exit_frees_asset_slot(self):
        mgr = make_mgr(max_per_asset=1, max_total_positions=6, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        allowed, _ = mgr.can_enter("btc", "DOWN", 10.0)
        assert not allowed

        mgr.record_exit("btc-5m-1")

        allowed, _ = mgr.can_enter("btc", "DOWN", 10.0)
        assert allowed


# ─── Max Directional USD Tests ──────────────────────────────────────────────

class TestMaxDirectionalUSD:

    def test_blocks_when_usd_exceeded(self):
        mgr = make_mgr(max_directional_usd=150.0, max_total_positions=6,
                        max_same_direction=5, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 80.0)
        mgr.record_entry("eth-5m-1", "eth", "UP", 60.0)

        # $80 + $60 = $140 UP. Adding $20 = $160 > $150
        allowed, reason = mgr.can_enter("sol", "UP", 20.0)
        assert not allowed
        assert "max_directional_usd" in reason

    def test_allows_under_limit(self):
        mgr = make_mgr(max_directional_usd=150.0, max_total_positions=6,
                        max_same_direction=5, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 80.0)

        # $80 + $50 = $130 <= $150
        allowed, reason = mgr.can_enter("eth", "UP", 50.0)
        assert allowed

    def test_opposite_direction_usd_independent(self):
        mgr = make_mgr(max_directional_usd=150.0, max_total_positions=6,
                        max_same_direction=5, correlation_lockout=False)

        # Fill UP direction to near limit
        mgr.record_entry("btc-5m-1", "btc", "UP", 140.0)

        # UP blocked
        allowed, _ = mgr.can_enter("eth", "UP", 20.0)
        assert not allowed

        # DOWN has separate budget — should be fine
        allowed, reason = mgr.can_enter("eth", "DOWN", 140.0)
        assert allowed

    def test_exit_frees_usd_budget(self):
        mgr = make_mgr(max_directional_usd=100.0, max_total_positions=6,
                        max_same_direction=5, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 90.0)

        # $90 + $20 = $110 > $100
        allowed, _ = mgr.can_enter("eth", "UP", 20.0)
        assert not allowed

        mgr.record_exit("btc-5m-1")

        # Now $0 + $20 = $20 <= $100
        allowed, _ = mgr.can_enter("eth", "UP", 20.0)
        assert allowed


# ─── Max Total Positions Tests ──────────────────────────────────────────────

class TestMaxTotalPositions:

    def test_blocks_at_hard_cap(self):
        mgr = make_mgr(max_total_positions=3, max_same_direction=5,
                        max_per_asset=3, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)
        mgr.record_entry("eth-5m-1", "eth", "DOWN", 10.0)
        mgr.record_entry("sol-5m-1", "sol", "UP", 10.0)

        # 4th position blocked regardless of direction/asset
        allowed, reason = mgr.can_enter("btc", "DOWN", 10.0)
        assert not allowed
        assert "max_total_positions" in reason

    def test_exit_frees_total_slot(self):
        mgr = make_mgr(max_total_positions=2, max_same_direction=5,
                        max_per_asset=3, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)
        mgr.record_entry("eth-5m-1", "eth", "DOWN", 10.0)

        allowed, _ = mgr.can_enter("sol", "UP", 10.0)
        assert not allowed

        mgr.record_exit("eth-5m-1")

        allowed, _ = mgr.can_enter("sol", "UP", 10.0)
        assert allowed


# ─── Correlation Lockout Tests ──────────────────────────────────────────────

class TestCorrelationLockout:

    def test_lockout_blocks_same_direction_different_asset(self):
        mgr = make_mgr(correlation_lockout=True, correlation_lockout_secs=30,
                        max_same_direction=5, max_total_positions=6)

        # BTC enters UP → starts lockout
        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        # ETH UP should be blocked (same direction, different asset)
        allowed, reason = mgr.can_enter("eth", "UP", 10.0)
        assert not allowed
        assert "correlation_lockout" in reason

        # SOL UP also blocked
        allowed, reason = mgr.can_enter("sol", "UP", 10.0)
        assert not allowed
        assert "correlation_lockout" in reason

    def test_lockout_allows_same_asset(self):
        """Same-asset entries are NOT blocked by correlation lockout
        (they're handled by max_per_asset instead)."""
        mgr = make_mgr(correlation_lockout=True, correlation_lockout_secs=30,
                        max_per_asset=3, max_same_direction=5, max_total_positions=6)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        # BTC 15m UP should NOT be blocked by correlation lockout
        allowed, reason = mgr.can_enter("btc", "UP", 10.0)
        assert allowed

    def test_lockout_allows_opposite_direction(self):
        """Opposite direction entries are never blocked by correlation lockout."""
        mgr = make_mgr(correlation_lockout=True, correlation_lockout_secs=30,
                        max_same_direction=5, max_total_positions=6)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        # ETH DOWN should be fine (different direction)
        allowed, reason = mgr.can_enter("eth", "DOWN", 10.0)
        assert allowed

    def test_lockout_expires(self):
        mgr = make_mgr(correlation_lockout=True, correlation_lockout_secs=10,
                        max_same_direction=5, max_total_positions=6)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        # Immediately blocked
        allowed, _ = mgr.can_enter("eth", "UP", 10.0)
        assert not allowed

        # Manually expire the lockout by backdating it
        for lo in mgr._lockouts:
            lo.lockout_until = time.time() - 1

        # Now allowed
        allowed, reason = mgr.can_enter("eth", "UP", 10.0)
        assert allowed

    def test_lockout_disabled(self):
        mgr = make_mgr(correlation_lockout=False, max_same_direction=5,
                        max_total_positions=6)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        # Should be allowed immediately since lockout disabled
        allowed, reason = mgr.can_enter("eth", "UP", 10.0)
        assert allowed

    def test_multiple_lockouts_from_different_assets(self):
        """If BTC and ETH both enter UP, SOL should be locked out by both."""
        mgr = make_mgr(correlation_lockout=True, correlation_lockout_secs=30,
                        max_same_direction=5, max_total_positions=6, max_per_asset=3)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        # Manually let BTC's lockout apply, then add ETH entry
        # ETH can't enter due to BTC lockout — record it manually to test
        # (In real bot, ETH would be blocked, but let's test what happens if
        # lockout is only 1s and ETH enters after BTC's expires)
        mgr.record_entry("eth-5m-1", "eth", "UP", 10.0)

        # SOL should be blocked (ETH lockout active even if BTC's was somehow expired)
        allowed, reason = mgr.can_enter("sol", "UP", 10.0)
        assert not allowed
        assert "correlation_lockout" in reason


# ─── Combined Limit Tests ──────────────────────────────────────────────────

class TestCombinedLimits:

    def test_most_restrictive_limit_wins(self):
        """If per-asset is 1 but same-direction is 5, per-asset should block."""
        mgr = make_mgr(max_per_asset=1, max_same_direction=5,
                        max_total_positions=6, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)

        # Same asset blocked by per-asset limit, not direction limit
        allowed, reason = mgr.can_enter("btc", "DOWN", 10.0)
        assert not allowed
        assert "max_per_asset" in reason

    def test_real_world_scenario_flash_crash(self):
        """
        Simulate a flash crash: BTC, ETH, SOL all signal DOWN simultaneously.
        With default config (max_same_direction=3), all 3 should enter.
        Then 5m markets on each asset also signal DOWN — those should be
        blocked by per-asset limit (max_per_asset=2) or same-direction (3 filled).
        """
        mgr = make_mgr(
            max_same_direction=3,
            max_per_asset=2,
            max_total_positions=4,
            correlation_lockout=False,  # Disable to test pure limits
        )

        # Wave 1: 15m markets all go DOWN
        mgr.record_entry("btc-15m-down", "btc", "DOWN", 20.0)
        mgr.record_entry("eth-15m-down", "eth", "DOWN", 20.0)
        mgr.record_entry("sol-15m-down", "sol", "DOWN", 20.0)

        # Wave 2: 5m markets also signal DOWN
        # Should be blocked — max_same_direction=3 is already full
        allowed, reason = mgr.can_enter("btc", "DOWN", 15.0)
        assert not allowed
        # Could be blocked by max_same_direction or max_total_positions
        assert "max_same_direction" in reason or "max_total_positions" in reason

    def test_mixed_directions_allowed(self):
        """Bot should handle mix of UP and DOWN positions correctly."""
        mgr = make_mgr(max_same_direction=2, max_total_positions=4,
                        max_per_asset=2, correlation_lockout=False)

        mgr.record_entry("btc-5m-up", "btc", "UP", 10.0)
        mgr.record_entry("eth-5m-down", "eth", "DOWN", 10.0)
        mgr.record_entry("sol-5m-up", "sol", "UP", 10.0)

        # 2 UP, 1 DOWN. UP is full, DOWN has room, but total is 3/4
        allowed, _ = mgr.can_enter("btc", "UP", 10.0)
        assert not allowed  # max_same_direction UP

        allowed, reason = mgr.can_enter("sol", "DOWN", 10.0)
        assert allowed  # DOWN only has 1, total would be 4/4


# ─── Record Entry / Exit Edge Cases ────────────────────────────────────────

class TestRecordEdgeCases:

    def test_exit_untracked_position(self):
        """Exit for a position that was never recorded should not crash."""
        mgr = make_mgr()
        # Should not raise
        mgr.record_exit("nonexistent-market")

    def test_double_exit_same_position(self):
        """Exiting the same position twice should be safe."""
        mgr = make_mgr(correlation_lockout=False)
        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)
        mgr.record_exit("btc-5m-1")
        mgr.record_exit("btc-5m-1")  # Should not crash or re-activate

        # Should be 0 active
        assert mgr._count_active() == 0

    def test_case_normalization(self):
        """Asset/direction should be case-insensitive."""
        mgr = make_mgr(max_per_asset=1, correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "BTC", "up", 10.0)

        # Should be blocked regardless of case
        allowed, _ = mgr.can_enter("btc", "DOWN", 10.0)
        assert not allowed

        allowed, _ = mgr.can_enter("BTC", "down", 10.0)
        assert not allowed


# ─── Exposure Summary Tests ─────────────────────────────────────────────────

class TestExposureSummary:

    def test_summary_empty(self):
        mgr = make_mgr()
        summary = mgr.get_exposure_summary()
        assert summary["total_active"] == 0
        assert summary["up_count"] == 0
        assert summary["down_count"] == 0
        assert summary["up_usd"] == 0
        assert summary["down_usd"] == 0

    def test_summary_with_positions(self):
        mgr = make_mgr(correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 25.0)
        mgr.record_entry("eth-5m-1", "eth", "DOWN", 15.0)
        mgr.record_entry("sol-5m-1", "sol", "UP", 10.0)

        summary = mgr.get_exposure_summary()
        assert summary["total_active"] == 3
        assert summary["up_count"] == 2
        assert summary["down_count"] == 1
        assert summary["up_usd"] == 35.0
        assert summary["down_usd"] == 15.0
        assert summary["by_asset"]["btc"] == 1
        assert summary["by_asset"]["eth"] == 1
        assert summary["by_asset"]["sol"] == 1

    def test_summary_after_exit(self):
        mgr = make_mgr(correlation_lockout=False)

        mgr.record_entry("btc-5m-1", "btc", "UP", 25.0)
        mgr.record_exit("btc-5m-1")

        summary = mgr.get_exposure_summary()
        assert summary["total_active"] == 0
        assert summary["up_usd"] == 0


# ─── Stats Tests ────────────────────────────────────────────────────────────

class TestStats:

    def test_stats_tracking(self):
        mgr = make_mgr(max_total_positions=2, correlation_lockout=False)

        mgr.can_enter("btc", "UP", 10.0)  # allowed
        mgr.record_entry("btc-5m-1", "btc", "UP", 10.0)
        mgr.record_entry("eth-5m-1", "eth", "DOWN", 10.0)
        mgr.can_enter("sol", "UP", 10.0)  # blocked (total=2)

        stats = mgr.get_stats()
        assert stats["total_checks"] == 2
        assert stats["allowed"] == 1
        assert stats["blocked_total_positions"] == 1


# ─── Config Validation Tests ────────────────────────────────────────────────

class TestConfigValidation:

    def test_default_config_valid(self):
        config = ExposureConfig()
        config.validate()  # Should not raise

    def test_invalid_max_same_direction(self):
        config = ExposureConfig(max_same_direction=1)
        with pytest.raises(AssertionError):
            config.validate()

    def test_invalid_max_per_asset(self):
        config = ExposureConfig(max_per_asset=0)
        with pytest.raises(AssertionError):
            config.validate()

    def test_invalid_directional_usd(self):
        config = ExposureConfig(max_directional_usd=10.0)
        with pytest.raises(AssertionError):
            config.validate()

    def test_invalid_lockout_secs(self):
        config = ExposureConfig(correlation_lockout_secs=5)
        with pytest.raises(AssertionError):
            config.validate()


# ─── Cleanup Tests ──────────────────────────────────────────────────────────

class TestCleanup:

    def test_cleanup_removes_stale_inactive(self):
        mgr = make_mgr(correlation_lockout=False)

        # Add a position and close it
        mgr.record_entry("old-market", "btc", "UP", 10.0)
        mgr.record_exit("old-market")

        # Fake the entry time to be 2 hours ago
        mgr.positions["old-market"].entry_time = time.time() - 7200

        mgr.cleanup()
        assert "old-market" not in mgr.positions

    def test_cleanup_keeps_active_positions(self):
        mgr = make_mgr(correlation_lockout=False)

        mgr.record_entry("active-market", "btc", "UP", 10.0)
        # Fake old entry time but still active
        mgr.positions["active-market"].entry_time = time.time() - 7200

        mgr.cleanup()
        assert "active-market" in mgr.positions

    def test_cleanup_keeps_recent_inactive(self):
        mgr = make_mgr(correlation_lockout=False)

        mgr.record_entry("recent-closed", "btc", "UP", 10.0)
        mgr.record_exit("recent-closed")
        # Entry time is now (recent) — should NOT be cleaned

        mgr.cleanup()
        assert "recent-closed" in mgr.positions


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
