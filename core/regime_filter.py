"""
GRIDPHANTOM-TARB Module 1: Regime Detection Filter
Priority: P0 - CRITICAL
File: core/regime_filter.py

Real-time regime classifier that categorizes each market window into
TRENDING, CHOPPY, or UNKNOWN. The bot only enters positions during
TRENDING regimes and sits out during CHOPPY periods.

Uses two metrics:
  - Directional Consistency Ratio (DCR): % of consecutive ticks moving same direction
  - Normalized Range (NR): price range / baseline volatility

Integration: Inserts into tarb_bot.py BEFORE conviction threshold check.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

logger = logging.getLogger("gridphantom.regime_filter")


class RegimeState(Enum):
    TRENDING = "TRENDING"
    CHOPPY = "CHOPPY"
    UNKNOWN = "UNKNOWN"


@dataclass
class RegimeFilterConfig:
    """Configuration for the Regime Detection Filter."""

    # DCR thresholds
    dcr_trend_threshold: float = 0.65       # Min DCR to classify as TRENDING (range: 0.55-0.80)
    dcr_chop_threshold: float = 0.55        # Max DCR to classify as CHOPPY (range: 0.50-0.60)

    # Normalized Range thresholds
    nr_trend_threshold: float = 1.5         # Min NR for TRENDING (range: 1.0-2.5)
    nr_chop_threshold: float = 0.8          # Max NR for CHOPPY (range: 0.5-1.2)

    # Lookback settings
    lookback_ticks: int = 30                # Number of recent RTDS ticks to analyze (range: 15-60)
    min_ticks: int = 10                     # Minimum ticks before classification is possible

    # Baseline volatility EMA
    baseline_ema_alpha: float = 0.1         # EMA smoothing factor (range: 0.05-0.25)
    baseline_window: int = 20               # Number of past windows for baseline (range: 10-50)

    # Override
    regime_override_conviction: float = 0.95  # Conviction that bypasses UNKNOWN (range: 0.90-0.99)
    # NOTE: Override does NOT apply to CHOPPY - if market is definitively choppy, no override.

    def validate(self) -> None:
        """Validate config parameters are within acceptable ranges."""
        assert 0.50 <= self.dcr_chop_threshold <= 0.60, \
            f"dcr_chop_threshold {self.dcr_chop_threshold} out of range [0.50, 0.60]"
        assert 0.55 <= self.dcr_trend_threshold <= 0.80, \
            f"dcr_trend_threshold {self.dcr_trend_threshold} out of range [0.55, 0.80]"
        assert self.dcr_chop_threshold < self.dcr_trend_threshold, \
            "dcr_chop_threshold must be < dcr_trend_threshold"
        assert 0.5 <= self.nr_chop_threshold <= 1.2, \
            f"nr_chop_threshold {self.nr_chop_threshold} out of range [0.5, 1.2]"
        assert 1.0 <= self.nr_trend_threshold <= 2.5, \
            f"nr_trend_threshold {self.nr_trend_threshold} out of range [1.0, 2.5]"
        assert self.nr_chop_threshold < self.nr_trend_threshold, \
            "nr_chop_threshold must be < nr_trend_threshold"
        assert 15 <= self.lookback_ticks <= 60, \
            f"lookback_ticks {self.lookback_ticks} out of range [15, 60]"
        assert 0.05 <= self.baseline_ema_alpha <= 0.25, \
            f"baseline_ema_alpha {self.baseline_ema_alpha} out of range [0.05, 0.25]"
        assert 10 <= self.baseline_window <= 50, \
            f"baseline_window {self.baseline_window} out of range [10, 50]"
        assert 0.90 <= self.regime_override_conviction <= 0.99, \
            f"regime_override_conviction {self.regime_override_conviction} out of range [0.90, 0.99]"


@dataclass
class RegimeSnapshot:
    """Diagnostic snapshot of a regime classification."""
    asset: str
    state: RegimeState
    dcr: float
    nr: float
    baseline_vol: float
    tick_count: int
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "asset": self.asset,
            "state": self.state.value,
            "dcr": round(self.dcr, 4),
            "nr": round(self.nr, 4),
            "baseline_vol": round(self.baseline_vol, 6),
            "tick_count": self.tick_count,
            "timestamp": self.timestamp,
        }


class AssetRegimeState:
    """Tracks regime state for a single asset."""

    def __init__(self, asset: str, config: RegimeFilterConfig):
        self.asset = asset
        self.config = config
        self.price_ticks: deque = deque(maxlen=config.lookback_ticks)
        self.baseline_vol: float = 0.0
        self.baseline_initialized: bool = False
        self._window_ranges: deque = deque(maxlen=config.baseline_window)
        self.last_regime: RegimeState = RegimeState.UNKNOWN
        self.last_snapshot: Optional[RegimeSnapshot] = None

    def add_tick(self, price: float) -> None:
        """Add a new price tick from Chainlink RTDS."""
        self.price_ticks.append(price)

    def update_baseline_window(self) -> None:
        """
        Called at the end of each market window to update baseline volatility.
        Computes the price range of the current tick buffer and feeds it into
        the EMA baseline.
        """
        if len(self.price_ticks) < 2:
            logger.debug(f"{self.asset} window close: only {len(self.price_ticks)} ticks, skipping baseline update")
            return

        ticks = list(self.price_ticks)
        window_range = max(ticks) - min(ticks)
        self._window_ranges.append(window_range)

        if not self.baseline_initialized and len(self._window_ranges) >= 3:
            # Initialize EMA with simple average of first few windows
            self.baseline_vol = sum(self._window_ranges) / len(self._window_ranges)
            self.baseline_initialized = True
            logger.info(
                f"{self.asset} baseline INITIALIZED: vol={self.baseline_vol:.6f} "
                f"from {len(self._window_ranges)} windows"
            )
        elif self.baseline_initialized:
            old_vol = self.baseline_vol
            self.baseline_vol = _update_baseline_vol(
                window_range, self.baseline_vol, self.config.baseline_ema_alpha
            )
            logger.debug(
                f"{self.asset} baseline updated: {old_vol:.6f} -> {self.baseline_vol:.6f} "
                f"(window_range={window_range:.6f})"
            )
        else:
            logger.info(
                f"{self.asset} baseline warmup: {len(self._window_ranges)}/3 windows "
                f"({len(self.price_ticks)} ticks in buffer)"
            )

    def classify(self) -> RegimeState:
        """Classify the current regime based on buffered ticks."""
        ticks = list(self.price_ticks)

        if len(ticks) < self.config.min_ticks:
            self.last_regime = RegimeState.UNKNOWN
            self.last_snapshot = RegimeSnapshot(
                asset=self.asset,
                state=RegimeState.UNKNOWN,
                dcr=0.0,
                nr=0.0,
                baseline_vol=self.baseline_vol,
                tick_count=len(ticks),
            )
            return RegimeState.UNKNOWN

        dcr = _compute_dcr(ticks)
        nr = _compute_nr(ticks, self.baseline_vol)

        state = _classify_regime(
            dcr=dcr,
            nr=nr,
            dcr_trend=self.config.dcr_trend_threshold,
            dcr_chop=self.config.dcr_chop_threshold,
            nr_trend=self.config.nr_trend_threshold,
            nr_chop=self.config.nr_chop_threshold,
        )

        self.last_regime = state
        self.last_snapshot = RegimeSnapshot(
            asset=self.asset,
            state=state,
            dcr=dcr,
            nr=nr,
            baseline_vol=self.baseline_vol,
            tick_count=len(ticks),
        )

        # Log at INFO when state changes or every 50th classification for diagnostics
        self._classify_count = getattr(self, '_classify_count', 0) + 1
        if state != getattr(self, '_prev_logged_state', None) or self._classify_count % 50 == 0:
            logger.info(
                f"{self.asset} regime={state.value} dcr={dcr:.3f} nr={nr:.3f} "
                f"baseline_vol={self.baseline_vol:.6f} baseline_init={self.baseline_initialized} "
                f"ticks={len(ticks)}"
            )
            self._prev_logged_state = state
        else:
            logger.debug(
                f"{self.asset} regime={state.value} dcr={dcr:.3f} nr={nr:.3f} "
                f"baseline_vol={self.baseline_vol:.6f} ticks={len(ticks)}"
            )

        return state


class RegimeFilter:
    """
    Multi-asset regime detection filter.

    Manages per-asset regime state and provides the main classify() interface
    used by the orchestrator (tarb_bot.py).
    """

    def __init__(self, config: Optional[RegimeFilterConfig] = None):
        self.config = config or RegimeFilterConfig()
        self.config.validate()
        self._assets: Dict[str, AssetRegimeState] = {}
        self._stats = {
            "total_classifications": 0,
            "trending": 0,
            "choppy": 0,
            "unknown": 0,
            "choppy_blocks": 0,
        }

    def _get_or_create_asset(self, asset: str) -> AssetRegimeState:
        """Get or lazily create the regime tracker for an asset."""
        if asset not in self._assets:
            self._assets[asset] = AssetRegimeState(asset, self.config)
            logger.info(f"Initialized regime tracker for {asset}")
        return self._assets[asset]

    def add_tick(self, asset: str, price: float) -> None:
        """Feed a new price tick for the given asset."""
        state = self._get_or_create_asset(asset)
        state.add_tick(price)

    def on_window_close(self, asset: str) -> None:
        """
        Called when a market window closes (e.g., end of 5m or 15m period).
        Updates baseline volatility for the asset.
        """
        state = self._get_or_create_asset(asset)
        state.update_baseline_window()

    def classify(self, asset: str) -> RegimeState:
        """
        Classify the current regime for the given asset.

        Returns:
            RegimeState.TRENDING  - safe to trade
            RegimeState.CHOPPY    - skip (no override possible)
            RegimeState.UNKNOWN   - skip unless conviction > regime_override_conviction
        """
        state = self._get_or_create_asset(asset)
        regime = state.classify()

        self._stats["total_classifications"] += 1
        self._stats[regime.value.lower()] += 1
        if regime == RegimeState.CHOPPY:
            self._stats["choppy_blocks"] += 1

        return regime

    def should_allow_entry(self, asset: str, conviction: float) -> tuple[bool, str]:
        """
        High-level entry check combining regime classification with conviction override.

        Args:
            asset: The asset symbol (BTC, ETH, SOL)
            conviction: The sigmoid conviction score (0.0 - 1.0)

        Returns:
            (allowed: bool, reason: str)
        """
        regime = self.classify(asset)

        if regime == RegimeState.TRENDING:
            return True, "regime=TRENDING"

        if regime == RegimeState.CHOPPY:
            # CHOPPY is never overridden, regardless of conviction
            return False, "regime=CHOPPY (no override)"

        # UNKNOWN: allow only if conviction exceeds override threshold
        if conviction >= self.config.regime_override_conviction:
            logger.info(
                f"{asset} regime=UNKNOWN but conviction={conviction:.3f} >= "
                f"{self.config.regime_override_conviction} → override allowed"
            )
            return True, f"regime=UNKNOWN, conviction_override={conviction:.3f}"

        return False, f"regime=UNKNOWN, conviction={conviction:.3f} < override threshold"

    def get_snapshot(self, asset: str) -> Optional[RegimeSnapshot]:
        """Get the last classification snapshot for an asset."""
        state = self._assets.get(asset)
        return state.last_snapshot if state else None

    def get_all_snapshots(self) -> Dict[str, Optional[RegimeSnapshot]]:
        """Get snapshots for all tracked assets."""
        return {
            asset: state.last_snapshot
            for asset, state in self._assets.items()
        }

    def get_stats(self) -> dict:
        """Return classification statistics."""
        return dict(self._stats)

    def set_baseline_vol(self, asset: str, vol: float) -> None:
        """
        Manually set the baseline volatility for an asset.
        Useful for initialization from saved state or backtesting.
        """
        state = self._get_or_create_asset(asset)
        state.baseline_vol = vol
        state.baseline_initialized = True


# ─── Pure functions (testable independently) ────────────────────────────────

def _compute_dcr(ticks: List[float]) -> float:
    """
    Compute Directional Consistency Ratio.

    Measures what percentage of consecutive price ticks move in the
    dominant direction. Returns 0.5 (random) to 1.0 (perfect trend).
    """
    if len(ticks) < 2:
        return 0.5

    deltas = [t2 - t1 for t1, t2 in zip(ticks[:-1], ticks[1:])]
    if not deltas:
        return 0.5

    # Filter out zero deltas (no price change)
    non_zero = [d for d in deltas if d != 0]
    if not non_zero:
        # All ticks identical → no directional info → treat as choppy
        return 0.5

    positive_ratio = sum(1 for d in non_zero if d > 0) / len(non_zero)
    dcr = max(positive_ratio, 1 - positive_ratio)

    return dcr


def _compute_nr(ticks: List[float], baseline_vol: float) -> float:
    """
    Compute Normalized Range.

    Price range over lookback window divided by baseline volatility.
    Higher NR = bigger move relative to normal.
    """
    if len(ticks) < 2 or baseline_vol <= 0:
        return 0.0

    price_range = max(ticks) - min(ticks)
    return price_range / baseline_vol


def _classify_regime(
    dcr: float,
    nr: float,
    dcr_trend: float,
    dcr_chop: float,
    nr_trend: float,
    nr_chop: float,
) -> RegimeState:
    """
    Core classification logic.

    TRENDING: dcr >= dcr_trend AND nr >= nr_trend
    CHOPPY:   dcr <= dcr_chop OR nr <= nr_chop
    UNKNOWN:  everything else
    """
    if dcr >= dcr_trend and nr >= nr_trend:
        return RegimeState.TRENDING

    if dcr <= dcr_chop or nr <= nr_chop:
        return RegimeState.CHOPPY

    return RegimeState.UNKNOWN


def _update_baseline_vol(new_range: float, current_ema: float, alpha: float = 0.1) -> float:
    """EMA baseline volatility update."""
    return alpha * new_range + (1 - alpha) * current_ema
