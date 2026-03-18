"""
GRIDPHANTOM-TARB Module 4: Conviction-Scaled Position Sizing
==============================================================
Replaces flat Kelly sizing with tiered conviction multipliers and
bankroll-aware caps. Integrates with Module 3 drawdown multiplier.

Design: Option C — bankroll-tiered caps + lower base % for small bankrolls.

Conviction Tiers:
    0.60–0.69  Marginal     0.5x
    0.70–0.79  Standard     0.75x
    0.80–0.89  High         1.0x (base)
    0.90–0.95  Very High    1.3x
    0.95–1.00  Extreme      1.6x

Bankroll Guards:
    < $200   → max multiplier capped at 1.0x, base_pct = small_bankroll_pct
    $200-500 → max multiplier capped at 1.3x, base_pct transitions toward full
    > $500   → full multipliers unlocked, base_pct = full rate
"""

import logging
from dataclasses import dataclass, field
from typing import List, Tuple, Optional

logger = logging.getLogger("gridphantom.position_sizer")


@dataclass
class SizerConfig:
    """Configuration for conviction-scaled position sizing."""

    # ── Conviction Tiers ──
    # Each tier: (min_conviction, max_conviction, multiplier, label)
    conviction_tiers: List[Tuple[float, float, float, str]] = field(default_factory=lambda: [
        (0.60, 0.70, 0.50, "Marginal"),
        (0.70, 0.80, 0.75, "Standard"),
        (0.80, 0.90, 1.00, "High"),
        (0.90, 0.95, 1.30, "Very High"),
        (0.95, 1.01, 1.60, "Extreme"),   # 1.01 upper to catch 1.0 exactly
    ])

    # ── Base Sizing ──
    per_market_budget_pct: float = 0.45       # Full base % of bankroll per position
    small_bankroll_budget_pct: float = 0.25   # Reduced base % for small bankrolls

    # ── Bankroll Tier Thresholds ──
    small_bankroll_cap: float = 200.0         # Below this: cap mult at 1.0x, use small base %
    mid_bankroll_cap: float = 500.0           # Below this: cap mult at 1.3x, interpolate base %
    # Above mid_bankroll_cap: full multipliers, full base %

    # ── Hard Limits ──
    min_order_usd: float = 1.0                # Polymarket minimum
    max_order_usd: float = 50.0               # Hard cap per position

    def validate(self):
        """Validate configuration parameters."""
        if not (0 < self.small_bankroll_budget_pct <= self.per_market_budget_pct <= 1.0):
            raise ValueError(
                f"Budget pcts must be: 0 < small({self.small_bankroll_budget_pct}) "
                f"<= full({self.per_market_budget_pct}) <= 1.0"
            )
        if not (0 < self.small_bankroll_cap < self.mid_bankroll_cap):
            raise ValueError(
                f"Bankroll caps must be: 0 < small({self.small_bankroll_cap}) "
                f"< mid({self.mid_bankroll_cap})"
            )
        if self.min_order_usd < 0:
            raise ValueError(f"min_order_usd must be >= 0, got {self.min_order_usd}")
        if self.max_order_usd < self.min_order_usd:
            raise ValueError(
                f"max_order_usd ({self.max_order_usd}) must be >= "
                f"min_order_usd ({self.min_order_usd})"
            )
        # Validate conviction tiers are contiguous and ordered
        for i, (lo, hi, mult, label) in enumerate(self.conviction_tiers):
            if lo >= hi:
                raise ValueError(f"Tier {label}: min ({lo}) must be < max ({hi})")
            if mult <= 0:
                raise ValueError(f"Tier {label}: multiplier must be > 0, got {mult}")


class PositionSizer:
    """
    Conviction-scaled position sizer with bankroll-aware caps.

    Usage:
        sizer = PositionSizer(config)
        size = sizer.compute_size(
            conviction=0.82,
            bankroll=150.0,
            drawdown_mult=1.0,  # from Module 3
        )
    """

    def __init__(self, config: Optional[SizerConfig] = None):
        self.config = config or SizerConfig()
        self.config.validate()

    def compute_size(
        self,
        conviction: float,
        bankroll: float,
        drawdown_mult: float = 1.0,
    ) -> float:
        """
        Compute position size in USD.

        Args:
            conviction: Signal conviction score (0.0–1.0)
            bankroll: Current bankroll in USD
            drawdown_mult: Multiplier from M3 drawdown guard (1.0/0.5/0.25/0.0)

        Returns:
            Position size in USD, clamped to [min_order, max_order].
            Returns 0.0 if inputs are invalid or drawdown_mult is 0.
        """
        # Guard: no trading if drawdown halted
        if drawdown_mult <= 0:
            return 0.0

        # Guard: invalid inputs
        if bankroll <= 0 or conviction < 0:
            return 0.0

        # Step 1: Get conviction multiplier
        conv_mult = self._get_conviction_multiplier(conviction)
        if conv_mult == 0.0:
            return 0.0

        # Step 2: Apply bankroll-tier cap to conviction multiplier
        capped_mult = self._apply_bankroll_cap(conv_mult, bankroll)

        # Step 3: Get effective base % based on bankroll size
        base_pct = self._get_base_pct(bankroll)

        # Step 4: Calculate raw size
        raw_size = bankroll * base_pct * capped_mult * drawdown_mult

        # Step 5: Clamp to hard limits
        if raw_size < self.config.min_order_usd:
            return 0.0  # Too small to trade
        size = min(raw_size, self.config.max_order_usd)

        return round(size, 2)

    def _get_conviction_multiplier(self, conviction: float) -> float:
        """Look up conviction tier multiplier."""
        for lo, hi, mult, label in self.config.conviction_tiers:
            if lo <= conviction < hi:
                return mult
        # Below minimum tier
        if conviction < self.config.conviction_tiers[0][0]:
            return 0.0
        # Above max (shouldn't happen with 1.01 upper bound, but safety)
        return self.config.conviction_tiers[-1][2]

    def _apply_bankroll_cap(self, conv_mult: float, bankroll: float) -> float:
        """Cap conviction multiplier based on bankroll size."""
        if bankroll < self.config.small_bankroll_cap:
            # Small bankroll: never size up above base
            return min(conv_mult, 1.0)
        elif bankroll < self.config.mid_bankroll_cap:
            # Mid bankroll: cap at 1.3x (unlock Very High but not Extreme)
            return min(conv_mult, 1.3)
        else:
            # Full bankroll: all multipliers unlocked
            return conv_mult

    def _get_base_pct(self, bankroll: float) -> float:
        """
        Get base budget percentage based on bankroll size.
        Interpolates linearly between small and full rates in the mid zone.
        """
        if bankroll <= self.config.small_bankroll_cap:
            return self.config.small_bankroll_budget_pct
        elif bankroll >= self.config.mid_bankroll_cap:
            return self.config.per_market_budget_pct
        else:
            # Linear interpolation between small and full
            progress = (bankroll - self.config.small_bankroll_cap) / (
                self.config.mid_bankroll_cap - self.config.small_bankroll_cap
            )
            return (
                self.config.small_bankroll_budget_pct
                + progress * (self.config.per_market_budget_pct - self.config.small_bankroll_budget_pct)
            )

    def get_sizing_info(
        self,
        conviction: float,
        bankroll: float,
        drawdown_mult: float = 1.0,
    ) -> dict:
        """
        Get detailed sizing breakdown for logging/dashboard.
        """
        conv_mult = self._get_conviction_multiplier(conviction)
        capped_mult = self._apply_bankroll_cap(conv_mult, bankroll) if conv_mult > 0 else 0.0
        base_pct = self._get_base_pct(bankroll)
        size = self.compute_size(conviction, bankroll, drawdown_mult)

        # Find tier label
        tier_label = "Below minimum"
        for lo, hi, mult, label in self.config.conviction_tiers:
            if lo <= conviction < hi:
                tier_label = label
                break

        # Bankroll tier
        if bankroll < self.config.small_bankroll_cap:
            bankroll_tier = "Small"
        elif bankroll < self.config.mid_bankroll_cap:
            bankroll_tier = "Mid"
        else:
            bankroll_tier = "Full"

        was_capped = capped_mult < conv_mult

        return {
            "conviction": conviction,
            "conviction_tier": tier_label,
            "conviction_mult": conv_mult,
            "capped_mult": capped_mult,
            "was_capped": was_capped,
            "bankroll": bankroll,
            "bankroll_tier": bankroll_tier,
            "base_pct": round(base_pct, 4),
            "drawdown_mult": drawdown_mult,
            "final_size": size,
        }
