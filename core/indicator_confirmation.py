"""
GRIDPHANTOM-TARB: Indicator Confirmation Module
=================================================
Extracted from SimpleDirect's multi-signal strategy engine.

Takes TARB's sigmoid-derived conviction and a proposed direction,
then adjusts conviction based on whether 4 technical indicators
(RSI, MACD, Momentum, EMA Cross) agree or disagree with the direction.

This does NOT replace TARB's temporal lag detection — it validates
signal quality. TARB detects the opportunity (speed), this confirms
the quality (accuracy).

Adjustment range: -0.15 to +0.12
  4/4 agree:  up to +0.12
  3/4 agree:  +0.05 to +0.08
  2/4 split:  ~0 (neutral)
  1/4 agree:  -0.05 to -0.08
  0/4 agree:  up to -0.15

Usage:
    from core.indicator_confirmation import IndicatorConfirmation
    ic = IndicatorConfirmation()
    adjusted = ic.adjust_conviction(
        conviction=0.72,
        direction="UP",
        closes=[...],  # 30+ close prices
    )
"""

import logging
import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

logger = logging.getLogger("tarb.indicator_confirmation")


@dataclass
class IndicatorConfig:
    """Configuration for indicator confirmation layer."""
    # Indicator parameters
    rsi_period: int = 14
    rsi_overbought: float = 70.0
    rsi_oversold: float = 30.0
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    ema_fast: int = 5
    ema_slow: int = 15
    momentum_lookback: int = 3

    # Adjustment parameters
    per_indicator_weight: float = 0.07     # Max adjustment per indicator
    max_positive_adj: float = 0.12         # Cap on total positive adjustment
    max_negative_adj: float = 0.15         # Cap on total negative adjustment (absolute)

    # Enable/disable
    enabled: bool = True

    # Minimum candles required
    min_candles: int = 30


@dataclass
class ConfirmationResult:
    """Detailed result of indicator confirmation."""
    original_conviction: float
    adjusted_conviction: float
    adjustment: float
    direction: str
    agree_count: int
    disagree_count: int
    neutral_count: int
    indicators: dict   # name -> {direction, strength}


class IndicatorConfirmation:
    """
    Technical indicator confirmation layer for TARB.

    Runs 4 indicators against candle data and adjusts TARB's
    sigmoid conviction based on agreement with the proposed direction.
    """

    def __init__(self, config: Optional[IndicatorConfig] = None):
        self.config = config or IndicatorConfig()

    def adjust_conviction(
        self,
        conviction: float,
        direction: str,
        closes: List[float],
    ) -> float:
        """
        Adjust conviction based on indicator agreement.

        Args:
            conviction: TARB's sigmoid-derived conviction (0.0-1.0)
            direction: Proposed direction ("UP" or "DOWN")
            closes: List of recent close prices (oldest first, 30+ needed)

        Returns:
            Adjusted conviction, bounded by +/-max adjustment from original.
        """
        if not self.config.enabled:
            return conviction

        if len(closes) < self.config.min_candles:
            logger.debug(f"[INDICATORS] Only {len(closes)} candles, need {self.config.min_candles} -- skipping")
            return conviction

        result = self.get_confirmation(conviction, direction, closes)
        return result.adjusted_conviction

    def get_confirmation(
        self,
        conviction: float,
        direction: str,
        closes: List[float],
    ) -> ConfirmationResult:
        """
        Full confirmation analysis with detailed breakdown.
        """
        if len(closes) < self.config.min_candles:
            return ConfirmationResult(
                original_conviction=conviction,
                adjusted_conviction=conviction,
                adjustment=0.0,
                direction=direction,
                agree_count=0, disagree_count=0, neutral_count=4,
                indicators={},
            )

        # Run all 4 indicators
        ind_momentum = self._eval_momentum(closes)
        ind_rsi = self._eval_rsi(closes)
        ind_macd = self._eval_macd(closes)
        ind_ema = self._eval_ema_cross(closes)

        indicators = {
            "momentum": ind_momentum,
            "rsi": ind_rsi,
            "macd": ind_macd,
            "ema_cross": ind_ema,
        }

        # Compute adjustment
        adjustment = 0.0
        agree_count = 0
        disagree_count = 0
        neutral_count = 0

        for name, (ind_dir, strength) in indicators.items():
            if ind_dir == "HOLD":
                neutral_count += 1
                continue
            if ind_dir == direction:
                adjustment += strength * self.config.per_indicator_weight
                agree_count += 1
            else:
                adjustment -= strength * self.config.per_indicator_weight
                disagree_count += 1

        # Clamp adjustment
        adjustment = max(-self.config.max_negative_adj, min(self.config.max_positive_adj, adjustment))

        adjusted = max(0.0, min(1.0, conviction + adjustment))

        logger.info(
            f"[INDICATORS] {direction} conv={conviction:.3f} -> {adjusted:.3f} "
            f"(adj={adjustment:+.3f}, agree={agree_count}, disagree={disagree_count}, "
            f"neutral={neutral_count})"
        )

        return ConfirmationResult(
            original_conviction=conviction,
            adjusted_conviction=adjusted,
            adjustment=adjustment,
            direction=direction,
            agree_count=agree_count,
            disagree_count=disagree_count,
            neutral_count=neutral_count,
            indicators={k: {"direction": v[0], "strength": round(v[1], 3)} for k, v in indicators.items()},
        )

    # ─── Technical Indicators ─────────────────────────────────────

    def _eval_momentum(self, closes: List[float]) -> Tuple[str, float]:
        """Short-term momentum: current vs N candles ago."""
        lookback = min(self.config.momentum_lookback, len(closes) - 1)
        if lookback < 1:
            return ("HOLD", 0.0)
        current = closes[-1]
        past = closes[-(lookback + 1)]
        if past == 0:
            return ("HOLD", 0.0)
        pct = ((current - past) / past) * 100
        strength = min(1.0, abs(pct) / 0.5)
        if pct > 0.02:
            return ("UP", strength)
        elif pct < -0.02:
            return ("DOWN", strength)
        return ("HOLD", 0.0)

    def _eval_rsi(self, closes: List[float]) -> Tuple[str, float]:
        """RSI direction and strength."""
        rsi = self._compute_rsi(closes, self.config.rsi_period)
        if rsi > self.config.rsi_overbought:
            strength = min(1.0, (rsi - self.config.rsi_overbought) / 15)
            return ("DOWN", strength)
        elif rsi < self.config.rsi_oversold:
            strength = min(1.0, (self.config.rsi_oversold - rsi) / 15)
            return ("UP", strength)
        else:
            center = 50.0
            if rsi > center:
                strength = (rsi - center) / (self.config.rsi_overbought - center) * 0.3
                return ("UP", strength)
            else:
                strength = (center - rsi) / (center - self.config.rsi_oversold) * 0.3
                return ("DOWN", strength)

    def _eval_macd(self, closes: List[float]) -> Tuple[str, float]:
        """MACD histogram direction and strength."""
        macd_line, signal_line, histogram = self._compute_macd(
            closes, self.config.macd_fast, self.config.macd_slow, self.config.macd_signal
        )
        if histogram == 0:
            return ("HOLD", 0.0)
        direction = "UP" if histogram > 0 else "DOWN"
        normalized = abs(histogram) / (closes[-1] if closes[-1] != 0 else 1) * 10000
        strength = min(1.0, normalized / 10)
        # Boost on crossover
        if len(closes) > 2:
            prev_macd, prev_sig, prev_hist = self._compute_macd(
                closes[:-1], self.config.macd_fast, self.config.macd_slow, self.config.macd_signal
            )
            if prev_hist * histogram < 0:
                strength = min(1.0, strength * 1.5)
        return (direction, strength)

    def _eval_ema_cross(self, closes: List[float]) -> Tuple[str, float]:
        """EMA fast/slow crossover direction and strength."""
        ema_fast = self._compute_ema(closes, self.config.ema_fast)
        ema_slow = self._compute_ema(closes, self.config.ema_slow)
        if not ema_fast or not ema_slow:
            return ("HOLD", 0.0)
        diff = ema_fast[-1] - ema_slow[-1]
        if diff == 0:
            return ("HOLD", 0.0)
        direction = "UP" if diff > 0 else "DOWN"
        spread_pct = abs(diff) / closes[-1] * 100 if closes[-1] != 0 else 0
        strength = min(1.0, spread_pct / 0.15)
        # Boost on crossover
        if len(ema_fast) >= 2 and len(ema_slow) >= 2:
            prev_diff = ema_fast[-2] - ema_slow[-2]
            if prev_diff * diff < 0:
                strength = min(1.0, strength * 2.0)
        return (direction, strength)

    # ─── Pure Computation Functions ───────────────────────────────

    @staticmethod
    def _compute_ema(data: List[float], period: int) -> List[float]:
        if not data:
            return []
        if len(data) < period:
            return [sum(data) / len(data)] * len(data)
        multiplier = 2 / (period + 1)
        ema_values = [sum(data[:period]) / period]
        for price in data[period:]:
            ema_values.append(price * multiplier + ema_values[-1] * (1 - multiplier))
        return ema_values

    @staticmethod
    def _compute_rsi(closes: List[float], period: int = 14) -> float:
        if len(closes) < period + 1:
            return 50.0
        deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [d if d > 0 else 0 for d in deltas]
        losses = [-d if d < 0 else 0 for d in deltas]
        avg_gain = sum(gains[:period]) / period
        avg_loss = sum(losses[:period]) / period
        for i in range(period, len(deltas)):
            avg_gain = (avg_gain * (period - 1) + gains[i]) / period
            avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            return 100.0
        return 100 - (100 / (1 + avg_gain / avg_loss))

    @staticmethod
    def _compute_macd(closes: List[float], fast: int = 12, slow: int = 26, signal: int = 9):
        if len(closes) < slow + signal:
            return 0.0, 0.0, 0.0
        ema_fast = IndicatorConfirmation._compute_ema(closes, fast)
        ema_slow = IndicatorConfirmation._compute_ema(closes, slow)
        min_len = min(len(ema_fast), len(ema_slow))
        macd_line = [ema_fast[-(min_len - i)] - ema_slow[-(min_len - i)] for i in range(min_len)]
        if len(macd_line) < signal:
            return macd_line[-1] if macd_line else 0.0, 0.0, 0.0
        signal_line = IndicatorConfirmation._compute_ema(macd_line, signal)
        return macd_line[-1], signal_line[-1], macd_line[-1] - signal_line[-1]
