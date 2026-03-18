"""
GRIDPHANTOM-TARB Module 2: Cross-Asset Exposure Cap
Priority: P1 - HIGH
File: core/exposure_manager.py

Tracks all active positions across assets and directions, enforcing
maximum directional exposure limits before allowing new entries.
Includes correlation lockout to prevent piling into the same directional
trade across BTC/ETH/SOL in the first N seconds of a move.

Integration: Inserts into tarb_bot.py AFTER signal evaluation passes,
BEFORE order execution.

Key limits enforced:
  - max_same_direction: Max positions in same direction across all assets
  - max_per_asset: Max concurrent positions on a single asset
  - max_directional_usd: Max total USD at risk in one direction
  - max_total_positions: Hard cap on total open positions
  - correlation_lockout: Blocks same-direction entries on other assets
    for N seconds after first entry
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("gridphantom.exposure_manager")


@dataclass
class ExposureConfig:
    """Configuration for the Cross-Asset Exposure Cap."""

    max_same_direction: int = 3         # Max positions in same direction (UP or DOWN) across all assets (range: 2-5)
    max_per_asset: int = 2              # Max concurrent positions on a single asset across timeframes (range: 1-3)
    max_directional_usd: float = 150.0  # Max total USD at risk in one direction (range: 50-500)
    max_total_positions: int = 4        # Hard cap on total open positions regardless of direction (range: 2-6)

    # Correlation lockout
    correlation_lockout: bool = True    # Enable correlation lockout timer
    correlation_lockout_secs: int = 30  # Seconds to block same-direction entries on other assets (range: 10-60)

    # Enable/disable the entire module
    enabled: bool = True

    def validate(self) -> None:
        """Validate config parameters are within acceptable ranges."""
        assert 2 <= self.max_same_direction <= 5, \
            f"max_same_direction {self.max_same_direction} out of range [2, 5]"
        assert 1 <= self.max_per_asset <= 3, \
            f"max_per_asset {self.max_per_asset} out of range [1, 3]"
        assert 50.0 <= self.max_directional_usd <= 500.0, \
            f"max_directional_usd {self.max_directional_usd} out of range [50, 500]"
        assert 2 <= self.max_total_positions <= 6, \
            f"max_total_positions {self.max_total_positions} out of range [2, 6]"
        assert 10 <= self.correlation_lockout_secs <= 60, \
            f"correlation_lockout_secs {self.correlation_lockout_secs} out of range [10, 60]"


@dataclass
class TrackedPosition:
    """Lightweight position record for exposure tracking."""
    market_id: str          # Unique market identifier (e.g., market slug)
    asset: str              # BTC, ETH, SOL
    direction: str          # UP or DOWN
    size_usd: float         # Dollar amount at risk
    entry_time: float       # time.time() when entered
    is_active: bool = True  # False once resolved/closed


@dataclass
class LockoutEntry:
    """Tracks a correlation lockout timer."""
    direction: str          # The direction that triggered the lockout
    source_asset: str       # The asset that triggered it
    entry_time: float       # When the triggering position was entered
    lockout_until: float    # time.time() when lockout expires


class ExposureManager:
    """
    Cross-asset exposure manager.

    Tracks all active positions and enforces:
    1. Max same-direction position count
    2. Max per-asset position count
    3. Max directional USD exposure
    4. Max total positions (hard cap)
    5. Correlation lockout timer

    Usage:
        mgr = ExposureManager(ExposureConfig())

        # Before placing an order:
        allowed, reason = mgr.can_enter("btc", "UP", 11.31)
        if not allowed:
            logger.info(f"Blocked: {reason}")
            return

        # After order fills:
        mgr.record_entry("btc-5m-market-slug", "btc", "UP", 11.31)

        # When position resolves:
        mgr.record_exit("btc-5m-market-slug")
    """

    def __init__(self, config: Optional[ExposureConfig] = None):
        self.config = config or ExposureConfig()
        if self.config.enabled:
            self.config.validate()
        self.positions: Dict[str, TrackedPosition] = {}
        self._lockouts: List[LockoutEntry] = []
        self._stats = {
            "total_checks": 0,
            "allowed": 0,
            "blocked_same_direction": 0,
            "blocked_per_asset": 0,
            "blocked_directional_usd": 0,
            "blocked_total_positions": 0,
            "blocked_correlation_lockout": 0,
        }

    # ─── Core Gate ───────────────────────────────────────────────────────────

    def can_enter(self, asset: str, direction: str, size_usd: float) -> Tuple[bool, str]:
        """
        Check if a new position is allowed under all exposure limits.

        Args:
            asset: Asset symbol (e.g., "btc", "eth", "sol")
            direction: Trade direction ("UP" or "DOWN")
            size_usd: Dollar amount of the proposed position

        Returns:
            (allowed: bool, reason: str)
        """
        if not self.config.enabled:
            return True, "exposure_cap_disabled"

        self._stats["total_checks"] += 1

        # Normalize inputs
        asset = asset.lower()
        direction = direction.upper()

        # ── Check 1: Total positions hard cap ────────────────────────────
        active_count = self._count_active()
        if active_count >= self.config.max_total_positions:
            self._stats["blocked_total_positions"] += 1
            reason = f"max_total_positions ({active_count}/{self.config.max_total_positions})"
            logger.info(f"Exposure blocked: {reason}")
            return False, reason

        # ── Check 2: Same-direction count ────────────────────────────────
        same_dir_count = self._count_active_by_direction(direction)
        if same_dir_count >= self.config.max_same_direction:
            self._stats["blocked_same_direction"] += 1
            reason = f"max_same_direction {direction} ({same_dir_count}/{self.config.max_same_direction})"
            logger.info(f"Exposure blocked: {reason}")
            return False, reason

        # ── Check 3: Per-asset count ─────────────────────────────────────
        same_asset_count = self._count_active_by_asset(asset)
        if same_asset_count >= self.config.max_per_asset:
            self._stats["blocked_per_asset"] += 1
            reason = f"max_per_asset {asset} ({same_asset_count}/{self.config.max_per_asset})"
            logger.info(f"Exposure blocked: {reason}")
            return False, reason

        # ── Check 4: Directional USD exposure ────────────────────────────
        same_dir_usd = self._sum_usd_by_direction(direction)
        if same_dir_usd + size_usd > self.config.max_directional_usd:
            self._stats["blocked_directional_usd"] += 1
            reason = (
                f"max_directional_usd {direction} "
                f"(${same_dir_usd:.2f} + ${size_usd:.2f} = ${same_dir_usd + size_usd:.2f} "
                f"> ${self.config.max_directional_usd:.2f})"
            )
            logger.info(f"Exposure blocked: {reason}")
            return False, reason

        # ── Check 5: Correlation lockout ─────────────────────────────────
        if self.config.correlation_lockout:
            lockout_reason = self._check_correlation_lockout(asset, direction)
            if lockout_reason:
                self._stats["blocked_correlation_lockout"] += 1
                logger.info(f"Exposure blocked: {lockout_reason}")
                return False, lockout_reason

        # All checks passed
        self._stats["allowed"] += 1
        return True, "ok"

    # ─── Position Tracking ───────────────────────────────────────────────────

    def record_entry(self, market_id: str, asset: str, direction: str, size_usd: float) -> None:
        """
        Record a new position entry. Call this AFTER order fills successfully.

        Also starts a correlation lockout timer if enabled.
        """
        asset = asset.lower()
        direction = direction.upper()
        now = time.time()

        pos = TrackedPosition(
            market_id=market_id,
            asset=asset,
            direction=direction,
            size_usd=size_usd,
            entry_time=now,
            is_active=True,
        )
        self.positions[market_id] = pos

        logger.debug(
            f"Exposure: recorded entry {direction} {asset} ${size_usd:.2f} "
            f"({market_id}) — active: {self._count_active()}"
        )

        # Start correlation lockout for other assets in same direction
        if self.config.correlation_lockout:
            lockout = LockoutEntry(
                direction=direction,
                source_asset=asset,
                entry_time=now,
                lockout_until=now + self.config.correlation_lockout_secs,
            )
            self._lockouts.append(lockout)
            logger.debug(
                f"Exposure: correlation lockout started — "
                f"{direction} entries on non-{asset} assets blocked for "
                f"{self.config.correlation_lockout_secs}s"
            )

    def record_exit(self, market_id: str) -> None:
        """
        Record a position exit/resolution. Call when a position closes.
        """
        pos = self.positions.get(market_id)
        if pos and pos.is_active:
            pos.is_active = False
            logger.debug(
                f"Exposure: recorded exit {pos.direction} {pos.asset} "
                f"({market_id}) — active: {self._count_active()}"
            )
        elif market_id not in self.positions:
            # Position wasn't tracked (e.g., opened before exposure manager started)
            # This is fine — just ignore silently
            logger.debug(f"Exposure: exit for untracked position {market_id}")

    # ─── Correlation Lockout ─────────────────────────────────────────────────

    def _check_correlation_lockout(self, asset: str, direction: str) -> Optional[str]:
        """
        Check if a correlation lockout is active for this asset + direction.

        Lockout blocks same-direction entries on DIFFERENT assets within
        the lockout window. Same-asset entries are NOT blocked by this
        (they're handled by max_per_asset).

        Returns reason string if blocked, None if allowed.
        """
        now = time.time()

        # Clean expired lockouts
        self._lockouts = [lo for lo in self._lockouts if lo.lockout_until > now]

        for lo in self._lockouts:
            # Only blocks if:
            # 1. Same direction as the lockout
            # 2. Different asset than the one that triggered it
            if lo.direction == direction and lo.source_asset != asset:
                remaining = lo.lockout_until - now
                return (
                    f"correlation_lockout: {lo.source_asset} {direction} entry "
                    f"{self.config.correlation_lockout_secs - remaining:.0f}s ago, "
                    f"{remaining:.0f}s remaining"
                )

        return None

    # ─── Query Helpers ───────────────────────────────────────────────────────

    def _count_active(self) -> int:
        """Count total active positions."""
        return sum(1 for p in self.positions.values() if p.is_active)

    def _count_active_by_direction(self, direction: str) -> int:
        """Count active positions in a specific direction."""
        return sum(
            1 for p in self.positions.values()
            if p.is_active and p.direction == direction
        )

    def _count_active_by_asset(self, asset: str) -> int:
        """Count active positions for a specific asset."""
        return sum(
            1 for p in self.positions.values()
            if p.is_active and p.asset == asset
        )

    def _sum_usd_by_direction(self, direction: str) -> float:
        """Sum USD exposure for a specific direction."""
        return sum(
            p.size_usd for p in self.positions.values()
            if p.is_active and p.direction == direction
        )

    def get_active_positions(self) -> List[TrackedPosition]:
        """Return list of all active positions."""
        return [p for p in self.positions.values() if p.is_active]

    def get_exposure_summary(self) -> dict:
        """Return a summary of current exposure state for dashboard/logging."""
        active = self.get_active_positions()
        up_count = sum(1 for p in active if p.direction == "UP")
        down_count = sum(1 for p in active if p.direction == "DOWN")
        up_usd = sum(p.size_usd for p in active if p.direction == "UP")
        down_usd = sum(p.size_usd for p in active if p.direction == "DOWN")

        by_asset = {}
        for p in active:
            by_asset.setdefault(p.asset, []).append(p.direction)

        # Count active lockouts
        now = time.time()
        active_lockouts = [lo for lo in self._lockouts if lo.lockout_until > now]

        return {
            "total_active": len(active),
            "max_total": self.config.max_total_positions,
            "up_count": up_count,
            "down_count": down_count,
            "up_usd": round(up_usd, 2),
            "down_usd": round(down_usd, 2),
            "max_dir_usd": self.config.max_directional_usd,
            "by_asset": {k: len(v) for k, v in by_asset.items()},
            "max_per_asset": self.config.max_per_asset,
            "active_lockouts": len(active_lockouts),
        }

    def get_stats(self) -> dict:
        """Return blocking statistics."""
        return dict(self._stats)

    def cleanup(self) -> None:
        """Remove inactive positions older than 1 hour to prevent memory leak."""
        now = time.time()
        stale_keys = [
            mid for mid, p in self.positions.items()
            if not p.is_active and (now - p.entry_time) > 3600
        ]
        for key in stale_keys:
            del self.positions[key]
        if stale_keys:
            logger.debug(f"Exposure: cleaned up {len(stale_keys)} stale positions")
