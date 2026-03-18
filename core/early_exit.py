"""
Early Exit System
=================
Take Profit + Stop Loss + Trailing Stop for TARB open positions.

Sells shares back to the CLOB orderbook before market resolution to either
lock in profit or limit losses. Runs as an independent async poll loop
alongside the main scan/resolution loops.

Three exit types (evaluated in priority order each poll tick):
  1. Take Profit  — price >= entry + tp_offset (conviction-scaled)
  2. Stop Loss    — price <= entry - sl_offset (fixed, time-decayed near close)
  3. Trailing Stop — price drops trail_offset below observed peak

Key design constraint: round-trip fees (buy + sell) must be accounted for.
TP minimum net profit floor prevents exits where fees consume all gains.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("tarb.early_exit")


# ─── Fee Helper (mirrors settings.py — avoids circular import) ─────────────────

FEE_RATE = 0.0625

def _fee(price: float) -> float:
    """Polymarket taker fee per share at given price."""
    if price <= 0.0 or price >= 1.0:
        return 0.0
    return price * (1.0 - price) * FEE_RATE

def _round_trip_fee(buy_price: float, sell_price: float) -> float:
    """Total fee for a buy + sell round trip."""
    return _fee(buy_price) + _fee(sell_price)


# ─── Conviction Tier Scaling ────────────────────────────────────────────────────

def _conviction_multipliers(conviction: float) -> Tuple[float, float]:
    """
    Return (tp_mult, trail_mult) for a given conviction score.

    Tier      Conviction    TP mult   Trail mult
    Marginal  0.60-0.69     0.7x      0.8x
    Standard  0.70-0.79     1.0x      1.0x
    High      0.80-0.89     1.2x      1.1x
    Very High 0.90-0.95     1.5x      1.3x
    Extreme   0.95-1.00     2.0x      1.5x
    """
    if conviction >= 0.95:
        return (2.0, 1.5)
    elif conviction >= 0.90:
        return (1.5, 1.3)
    elif conviction >= 0.80:
        return (1.2, 1.1)
    elif conviction >= 0.70:
        return (1.0, 1.0)
    else:  # 0.60-0.69 (marginal)
        return (0.7, 0.8)


# ─── Config ────────────────────────────────────────────────────────────────────

@dataclass
class EarlyExitConfig:
    """All configuration parameters for the Early Exit System."""

    # Master switch
    early_exit_enabled: bool = True

    # Polling
    poll_interval_secs: float = 5.0        # How often to check CLOB prices
    min_hold_secs: float = 30.0            # Minimum hold time before any exit allowed

    # ── Take Profit ──────────────────────────────────────────────────────
    tp_enabled: bool = True
    tp_offset: float = 0.10                # TP = entry + tp_offset (default: $0.10)
    tp_min_net_profit: float = 0.02        # Min net profit/share after round-trip fees
    tp_conviction_scale: bool = True       # Scale TP by conviction tier

    # ── Stop Loss ────────────────────────────────────────────────────────
    sl_enabled: bool = True
    sl_offset: float = 0.08                # SL = entry - sl_offset (default: $0.08)
    sl_time_decay: bool = True             # Tighten SL near market close
    sl_time_decay_mult: float = 0.5        # SL offset multiplier in final 60s
    sl_time_decay_window_secs: float = 60.0  # Window for SL tightening
    sl_min_price: float = 0.10             # Never set SL below this price

    # ── Trailing Stop ────────────────────────────────────────────────────
    trail_enabled: bool = True
    trail_offset: float = 0.06             # Sell when price drops this far below peak
    trail_activation: float = 0.04        # Trail only activates after price moves this far above entry
    trail_tighten_near_close: bool = True  # Tighten trail in final 60s
    trail_tighten_mult: float = 0.6       # Trail offset multiplier near close
    trail_tighten_window_secs: float = 60.0

    def __post_init__(self):
        # Range validation
        if not (3.0 <= self.poll_interval_secs <= 15.0):
            raise ValueError(f"poll_interval_secs must be 3-15, got {self.poll_interval_secs}")
        if not (0.0 <= self.min_hold_secs <= 120.0):
            raise ValueError(f"min_hold_secs must be 0-120, got {self.min_hold_secs}")
        if not (0.05 <= self.tp_offset <= 0.25):
            raise ValueError(f"tp_offset must be 0.05-0.25, got {self.tp_offset}")
        if not (0.01 <= self.tp_min_net_profit <= 0.05):
            raise ValueError(f"tp_min_net_profit must be 0.01-0.05, got {self.tp_min_net_profit}")
        if not (0.04 <= self.sl_offset <= 0.15):
            raise ValueError(f"sl_offset must be 0.04-0.15, got {self.sl_offset}")
        if not (0.05 <= self.sl_min_price <= 0.20):
            raise ValueError(f"sl_min_price must be 0.05-0.20, got {self.sl_min_price}")
        if not (0.03 <= self.trail_offset <= 0.12):
            raise ValueError(f"trail_offset must be 0.03-0.12, got {self.trail_offset}")
        if not (0.02 <= self.trail_activation <= 0.10):
            raise ValueError(f"trail_activation must be 0.02-0.10, got {self.trail_activation}")


# ─── Tracked Position ──────────────────────────────────────────────────────────

@dataclass
class TrackedPosition:
    """
    Tracks exit thresholds for a single open position.
    Created by EarlyExitManager.register_position() after a successful fill.
    """
    position_id: str
    token_id: str          # CLOB token to sell (UP or DOWN token)
    side: str              # "UP" or "DOWN"
    entry_price: float     # Fill price
    shares: float          # Number of shares held
    conviction: float      # Conviction score at entry (drives TP/trail scaling)
    market_close_ts: int   # Unix timestamp when market resolves

    # Computed thresholds (set by EarlyExitManager)
    tp_price: float = 0.0
    sl_price: float = 0.0
    trail_offset: float = 0.0
    trail_activation_price: float = 0.0  # Price at which trailing stop activates

    # Runtime state
    trail_peak: float = 0.0              # Highest observed bid since activation
    trail_active: bool = False           # Has trailing stop been activated?
    trail_price: float = 0.0            # Current trailing stop trigger price

    registered_at: float = field(default_factory=time.time)
    exited: bool = False
    exit_type: str = ""                  # "TP", "SL", "TRAIL", or "RESOLVED"
    sell_fail_count: int = 0             # Number of consecutive sell failures

    def secs_since_entry(self) -> float:
        return time.time() - self.registered_at

    def secs_to_close(self) -> float:
        return max(0.0, self.market_close_ts - time.time())


# ─── Exit Signal ───────────────────────────────────────────────────────────────

@dataclass
class ExitSignal:
    """Returned by check_exits() when a threshold is triggered."""
    position_id: str
    exit_type: str        # "TP", "SL", or "TRAIL"
    trigger_price: float  # The threshold price that was breached
    current_bid: float    # Actual CLOB bid at time of signal
    entry_price: float
    shares: float
    token_id: str
    conviction: float


# ─── Early Exit Manager ────────────────────────────────────────────────────────

class EarlyExitManager:
    """
    Manages exit thresholds for all open positions and evaluates them
    against live CLOB prices on each poll tick.

    Integration points (called from tarb_bot.py):
      - register_position()  — after successful fill
      - check_exits()        — in _early_exit_loop() every poll_interval_secs
      - remove_position()    — after resolution cleanup in _resolution_loop()
      - get_status()         — for dashboard display
    """

    def __init__(self, config: EarlyExitConfig):
        self.config = config
        self._positions: Dict[str, TrackedPosition] = {}

    # ─── Registration ─────────────────────────────────────────────────────────

    def register_position(
        self,
        position_id: str,
        entry_price: float,
        conviction: float,
        token_id: str,
        side: str,
        market_close_ts: int,
        shares: float,
    ) -> Optional[TrackedPosition]:
        """
        Compute and store exit thresholds for a newly filled position.
        Returns the TrackedPosition, or None if early_exit_enabled is False.
        """
        if not self.config.early_exit_enabled:
            return None

        tp_price = self._compute_tp(entry_price, conviction)
        sl_price = self._compute_sl(entry_price)
        t_offset = self._compute_trail_offset(conviction)
        trail_activation = entry_price + self.config.trail_activation

        pos = TrackedPosition(
            position_id=position_id,
            token_id=token_id,
            side=side,
            entry_price=entry_price,
            shares=shares,
            conviction=conviction,
            market_close_ts=market_close_ts,
            tp_price=tp_price,
            sl_price=sl_price,
            trail_offset=t_offset,
            trail_activation_price=trail_activation,
            trail_peak=entry_price,
            trail_price=entry_price - t_offset,
        )
        self._positions[position_id] = pos

        logger.info(
            f"[EARLY_EXIT] Registered {position_id} | side={side} entry={entry_price:.3f} "
            f"TP={tp_price:.3f} SL={sl_price:.3f} "
            f"trail_offset={t_offset:.3f} trail_activation={trail_activation:.3f} "
            f"conv={conviction:.2f}"
        )
        return pos

    # ─── Threshold Computation ─────────────────────────────────────────────────

    def _compute_tp(self, entry_price: float, conviction: float) -> float:
        """
        Compute take profit price.
        Applies conviction scaling if enabled.
        Enforces minimum net profit floor after round-trip fees.
        Returns 0.0 if TP is disabled.
        """
        if not self.config.tp_enabled:
            return 0.0

        if self.config.tp_conviction_scale:
            tp_mult, _ = _conviction_multipliers(conviction)
        else:
            tp_mult = 1.0

        raw_offset = self.config.tp_offset * tp_mult
        raw_tp = entry_price + raw_offset

        # Clamp to valid range
        raw_tp = min(raw_tp, 0.99)

        # Enforce minimum net profit after round-trip fees
        rt_fee = _round_trip_fee(entry_price, raw_tp)
        net_profit = raw_tp - entry_price - rt_fee
        if net_profit < self.config.tp_min_net_profit:
            # Solve for minimum TP where net_profit >= min_net_profit
            # Approximate: tp_price = entry + rt_fee + min_net_profit
            # (rt_fee depends on tp_price too, so we iterate once)
            approx_tp = entry_price + rt_fee + self.config.tp_min_net_profit
            approx_rt_fee = _round_trip_fee(entry_price, approx_tp)
            tp_price = entry_price + approx_rt_fee + self.config.tp_min_net_profit
            tp_price = round(min(tp_price, 0.99), 4)
        else:
            tp_price = round(raw_tp, 4)

        return tp_price

    def _compute_sl(self, entry_price: float) -> float:
        """
        Compute stop loss price.
        SL does not scale with conviction — a loss is a loss.
        Enforces sl_min_price floor.
        Returns 0.0 if SL is disabled.
        """
        if not self.config.sl_enabled:
            return 0.0

        sl = entry_price - self.config.sl_offset
        sl = max(sl, self.config.sl_min_price)
        return round(sl, 4)

    def _compute_trail_offset(self, conviction: float) -> float:
        """
        Compute trailing stop offset, optionally conviction-scaled.
        """
        if not self.config.trail_enabled:
            return 0.0

        if self.config.tp_conviction_scale:
            _, trail_mult = _conviction_multipliers(conviction)
        else:
            trail_mult = 1.0

        return round(self.config.trail_offset * trail_mult, 4)

    # ─── Exit Evaluation ───────────────────────────────────────────────────────

    def check_exits(self, current_prices: Dict[str, float]) -> List[ExitSignal]:
        """
        Evaluate all tracked positions against current CLOB bid prices.

        current_prices: mapping of token_id -> current best bid price

        Evaluation order per position:
          1. Min hold time enforced first (skip if too early)
          2. Take Profit
          3. Stop Loss
          4. Trailing Stop (update peak, check trigger)

        Returns list of ExitSignal for all triggered positions.
        """
        signals = []

        for pos_id, pos in list(self._positions.items()):
            if pos.exited:
                continue

            # Skip positions past market close (already resolved or about to be)
            if pos.secs_to_close() <= 0:
                logger.debug(f"[EARLY_EXIT] Position {pos_id} past market close, skipping")
                continue

            # Stop retrying after 3 consecutive sell failures (let resolution handle it)
            if pos.sell_fail_count >= 3:
                if not pos.exited:
                    logger.info(
                        f"[EARLY_EXIT] Position {pos_id} hit max sell retries ({pos.sell_fail_count}), "
                        f"deferring to resolution"
                    )
                    pos.exited = True
                    pos.exit_type = "DEFERRED"
                continue

            # Enforce minimum hold time
            if pos.secs_since_entry() < self.config.min_hold_secs:
                continue

            current_bid = current_prices.get(pos.token_id)
            if current_bid is None:
                logger.debug(f"[EARLY_EXIT] No price for token {pos.token_id} (pos={pos_id})")
                continue
            if current_bid <= 0.0 or current_bid >= 1.0:
                logger.debug(f"[EARLY_EXIT] Invalid bid {current_bid} for pos={pos_id}")
                continue

            # ── Tighten thresholds near market close ──
            effective_sl = self._effective_sl(pos)
            effective_trail_offset = self._effective_trail_offset(pos)

            # ── 1. Take Profit ──
            if self.config.tp_enabled and pos.tp_price > 0:
                if current_bid >= pos.tp_price:
                    logger.info(
                        f"[EARLY_EXIT] TP triggered: pos={pos_id} bid={current_bid:.4f} "
                        f">= tp={pos.tp_price:.4f}"
                    )
                    signals.append(ExitSignal(
                        position_id=pos_id,
                        exit_type="TP",
                        trigger_price=pos.tp_price,
                        current_bid=current_bid,
                        entry_price=pos.entry_price,
                        shares=pos.shares,
                        token_id=pos.token_id,
                        conviction=pos.conviction,
                    ))
                    pos.exited = True
                    pos.exit_type = "TP"
                    continue

            # ── 2. Stop Loss ──
            if self.config.sl_enabled and effective_sl > 0:
                if current_bid <= effective_sl:
                    logger.info(
                        f"[EARLY_EXIT] SL triggered: pos={pos_id} bid={current_bid:.4f} "
                        f"<= sl={effective_sl:.4f}"
                    )
                    signals.append(ExitSignal(
                        position_id=pos_id,
                        exit_type="SL",
                        trigger_price=effective_sl,
                        current_bid=current_bid,
                        entry_price=pos.entry_price,
                        shares=pos.shares,
                        token_id=pos.token_id,
                        conviction=pos.conviction,
                    ))
                    pos.exited = True
                    pos.exit_type = "SL"
                    continue

            # ── 3. Trailing Stop ──
            if self.config.trail_enabled and pos.trail_offset > 0:
                # Check activation
                if not pos.trail_active and current_bid >= pos.trail_activation_price:
                    pos.trail_active = True
                    pos.trail_peak = current_bid
                    pos.trail_price = round(current_bid - effective_trail_offset, 4)
                    logger.info(
                        f"[EARLY_EXIT] Trail activated: pos={pos_id} "
                        f"bid={current_bid:.4f} peak={pos.trail_peak:.4f} "
                        f"trigger={pos.trail_price:.4f}"
                    )

                if pos.trail_active:
                    # Update peak
                    if current_bid > pos.trail_peak:
                        pos.trail_peak = current_bid
                        pos.trail_price = round(current_bid - effective_trail_offset, 4)
                        logger.debug(
                            f"[EARLY_EXIT] Trail peak updated: pos={pos_id} "
                            f"peak={pos.trail_peak:.4f} trigger={pos.trail_price:.4f}"
                        )

                    # Check trigger
                    if current_bid <= pos.trail_price:
                        logger.info(
                            f"[EARLY_EXIT] TRAIL triggered: pos={pos_id} "
                            f"bid={current_bid:.4f} <= trigger={pos.trail_price:.4f} "
                            f"(peak={pos.trail_peak:.4f})"
                        )
                        signals.append(ExitSignal(
                            position_id=pos_id,
                            exit_type="TRAIL",
                            trigger_price=pos.trail_price,
                            current_bid=current_bid,
                            entry_price=pos.entry_price,
                            shares=pos.shares,
                            token_id=pos.token_id,
                            conviction=pos.conviction,
                        ))
                        pos.exited = True
                        pos.exit_type = "TRAIL"

        return signals

    def _effective_sl(self, pos: TrackedPosition) -> float:
        """Return effective SL price, tightened near market close if configured."""
        if not self.config.sl_enabled or pos.sl_price <= 0:
            return 0.0
        if self.config.sl_time_decay and pos.secs_to_close() <= self.config.sl_time_decay_window_secs:
            # Tighten SL toward entry price
            tightened_offset = self.config.sl_offset * self.config.sl_time_decay_mult
            tightened_sl = pos.entry_price - tightened_offset
            tightened_sl = max(tightened_sl, self.config.sl_min_price)
            return round(tightened_sl, 4)
        return pos.sl_price

    def _effective_trail_offset(self, pos: TrackedPosition) -> float:
        """Return effective trail offset, tightened near close if configured."""
        if not self.config.trail_enabled or pos.trail_offset <= 0:
            return pos.trail_offset
        if self.config.trail_tighten_near_close and pos.secs_to_close() <= self.config.trail_tighten_window_secs:
            return round(pos.trail_offset * self.config.trail_tighten_mult, 4)
        return pos.trail_offset

    # ─── Position Lifecycle ────────────────────────────────────────────────────

    def remove_position(self, position_id: str):
        """Remove a position from tracking (called after resolution or exit)."""
        if position_id in self._positions:
            del self._positions[position_id]
            logger.debug(f"[EARLY_EXIT] Removed position {position_id}")

    def mark_exited(self, position_id: str, exit_type: str):
        """Mark position as exited (prevents duplicate sell signals)."""
        pos = self._positions.get(position_id)
        if pos:
            pos.exited = True
            pos.exit_type = exit_type

    # ─── Status / Dashboard ────────────────────────────────────────────────────

    def get_status(self) -> List[dict]:
        """Return dashboard summary of all tracked positions and thresholds."""
        result = []
        for pos_id, pos in self._positions.items():
            result.append({
                "position_id": pos_id,
                "side": pos.side,
                "entry_price": pos.entry_price,
                "tp_price": pos.tp_price,
                "sl_price": pos.sl_price,
                "trail_active": pos.trail_active,
                "trail_peak": pos.trail_peak,
                "trail_trigger": pos.trail_price,
                "trail_offset": pos.trail_offset,
                "conviction": pos.conviction,
                "secs_since_entry": round(pos.secs_since_entry(), 1),
                "secs_to_close": round(pos.secs_to_close(), 1),
                "exited": pos.exited,
                "exit_type": pos.exit_type,
            })
        return result

    def tracked_position_ids(self) -> List[str]:
        """Return list of currently tracked position IDs."""
        return list(self._positions.keys())

    def get_position(self, position_id: str) -> Optional[TrackedPosition]:
        """Retrieve a specific tracked position by ID."""
        return self._positions.get(position_id)

    def active_count(self) -> int:
        """Number of currently tracked (non-exited) positions."""
        return sum(1 for p in self._positions.values() if not p.exited)
