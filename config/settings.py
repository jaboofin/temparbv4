"""
TARB Bot Configuration
======================
Temporal Arbitrage Bot for Polymarket 5m/15m Crypto Markets
All tunable parameters, fee calculations, and endpoint configuration.
"""

import os
from dataclasses import dataclass, field
from typing import List

# Load .env file if present
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv optional — env vars can be set directly

# ─── Endpoints ──────────────────────────────────────────────────────────────────

CLOB_HOST = "https://clob.polymarket.com"
GAMMA_API = "https://gamma-api.polymarket.com"
RTDS_WS = "wss://ws-live-data.polymarket.com"
CLOB_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
CHAIN_ID = 137  # Polygon

# ─── Credentials (from env) ─────────────────────────────────────────────────────

PRIVATE_KEY = os.getenv("POLY_PRIVATE_KEY", "")
FUNDER_ADDRESS = os.getenv("POLY_FUNDER_ADDRESS", "")
SIGNATURE_TYPE = int(os.getenv("POLY_SIGNATURE_TYPE", "1"))  # 1=email/magic, 2=browser wallet, 0=EOA

# ─── Asset Configuration ────────────────────────────────────────────────────────

@dataclass
class AssetConfig:
    name: str               # Display name
    slug: str               # URL slug prefix (e.g., "btc")
    rtds_binance: str       # Binance symbol (e.g., "btcusdt")
    rtds_chainlink: str     # Chainlink symbol (e.g., "btc/usd")
    enabled: bool = True

ASSETS = {
    "btc": AssetConfig("Bitcoin", "btc", "btcusdt", "btc/usd"),
    "eth": AssetConfig("Ethereum", "eth", "ethusdt", "eth/usd"),
    "sol": AssetConfig("Solana", "sol", "solusdt", "sol/usd"),
}

TIMEFRAMES = ["5m", "15m"]  # Supported market durations
TIMEFRAME_SECONDS = {"5m": 300, "15m": 900}

# ─── Polymarket Fee Formula ─────────────────────────────────────────────────────

FEE_RATE = 0.0625  # Polymarket taker fee rate constant

def taker_fee(price: float) -> float:
    """
    Exact Polymarket taker fee per $1 of shares.
    Fee = p * (1 - p) * FEE_RATE
    Peaks at 1.5625% when p=0.50, drops toward 0 at extremes.
    """
    return price * (1.0 - price) * FEE_RATE

def taker_fee_pct(price: float) -> float:
    """Fee as percentage of share cost."""
    if price <= 0 or price >= 1:
        return 0.0
    return taker_fee(price) / price * 100

def net_payout(price: float, size_usd: float) -> float:
    """
    Net profit if the position wins, after fees.
    Buy C shares at price p: cost = C * p, payout = C * 1.0
    Fee = C * p * (1 - p) * FEE_RATE
    Net = C * (1 - p) - fee
    """
    if price <= 0 or price >= 1:
        return 0.0
    shares = size_usd / price
    gross_profit = shares * (1.0 - price)
    fee = shares * taker_fee(price)
    return gross_profit - fee

def breakeven_edge(price: float) -> float:
    """
    Minimum required edge (true prob - market prob) to break even after fees.
    """
    if price <= 0 or price >= 1:
        return 0.0
    fee = taker_fee(price)
    return fee / (1.0 - price)

def implied_fair_price(move_bps: float) -> float:
    """
    Implied fair probability from RTDS price move (basis points).
    
    Calibrated sigmoid model fit to actual Polymarket 5m/15m market pricing:
      fair = min(0.96, 1 / (1 + exp(-|move| / 18)))
    
    Empirical calibration (Feb 2026 data):
      Move     Market   Model   Error
      7.5bps   0.633    0.603   -0.030
      15bps    0.704    0.697   -0.007
      25bps    0.791    0.800   +0.009
      40bps    0.880    0.902   +0.022
      75bps    0.938    0.960   +0.022
    
    RMSE=0.019 vs old linear model RMSE=0.123 (6x better fit).
    Slightly conservative at small moves (avoids false signals),
    slightly aggressive at medium moves (detects real lag).
    """
    import math
    magnitude = abs(move_bps)
    return min(0.96, 1.0 / (1.0 + math.exp(-magnitude / 18.0)))

# ─── Strategy Parameters ────────────────────────────────────────────────────────

@dataclass
class StrategyConfig:
    # ── Entry Thresholds ──
    min_price_move_bps: float = 15.0        # Min RTDS price move from anchor (basis points)
    min_odds_lag_cents: float = 0.04         # Min mispricing: RTDS says UP but odds still < 0.54
    min_net_edge: float = 0.02              # Min net edge after fees (2%)
    max_entry_price: float = 0.70           # Don't buy shares priced above this
    min_entry_price: float = 0.30           # Don't buy shares priced below this (too cheap = uncertain)

    # ── Position Sizing ──
    base_bet_usd: float = 5.0              # Default position size in USDC
    max_bet_usd: float = 25.0             # Maximum position size
    kelly_fraction: float = 0.25           # Quarter-Kelly for safety
    max_concurrent_positions: int = 3       # Max open positions at once

    # ── Timing ──
    min_remaining_secs: int = 60           # Don't enter with < 60s remaining
    max_entry_window_pct: float = 0.70     # Don't enter after 70% of market duration elapsed
    cooldown_secs: int = 10                # Cooldown between trades on same market

    # ── Risk Controls ──
    daily_loss_limit_usd: float = 50.0     # Stop trading if daily losses exceed this
    daily_trade_limit: int = 100           # Max trades per day
    max_slippage_cents: float = 0.03       # Max acceptable slippage from expected fill

    # ── Order Execution ──
    order_type: str = "FOK"                # FOK first, fallback to GTC
    gct_fallback: bool = True              # If FOK fails, try GTC with tight price
    gct_timeout_secs: int = 5              # Cancel GTC if not filled in 5s
    fill_verify_delay_secs: float = 1.0    # Wait before verifying fill

    # ── Regime Filter (Module 1) ──
    regime_filter_enabled: bool = True     # Enable/disable regime detection
    dcr_trend_threshold: float = 0.65      # Min directional consistency for TRENDING
    dcr_chop_threshold: float = 0.55       # Max DCR for CHOPPY
    nr_trend_threshold: float = 1.5        # Min normalized range for TRENDING
    nr_chop_threshold: float = 0.8         # Max normalized range for CHOPPY
    regime_lookback_ticks: int = 30        # Number of RTDS ticks to analyze
    regime_min_ticks: int = 10             # Min ticks before classification
    regime_baseline_ema_alpha: float = 0.1 # EMA smoothing for baseline vol
    regime_baseline_window: int = 20       # Past windows for baseline
    regime_override_conviction: float = 0.95  # Conviction to bypass UNKNOWN (never bypasses CHOPPY)

    # ── Cross-Asset Exposure Cap (Module 2) ──
    exposure_cap_enabled: bool = True       # Enable/disable exposure cap
    max_same_direction: int = 3             # Max positions in same direction across all assets (range: 2-5)
    max_per_asset: int = 2                  # Max concurrent positions on single asset (range: 1-3)
    max_directional_usd: float = 150.0      # Max total USD at risk in one direction (range: 50-500)
    max_total_positions: int = 4            # Hard cap on total open positions (range: 2-6)
    correlation_lockout: bool = True        # Block same-direction entries on other assets after first entry
    correlation_lockout_secs: int = 30      # Seconds to hold correlation lockout (range: 10-60)

    # ── Cumulative Drawdown Kill Switch (Module 3) ──
    drawdown_guard_enabled: bool = True     # Enable/disable drawdown guard
    drawdown_yellow_threshold: float = 0.15  # 15% from HWM → size cut to 50%
    drawdown_orange_threshold: float = 0.25  # 25% from HWM → size cut to 25%, conv floor 0.90
    drawdown_red_threshold: float = 0.40     # 40% from HWM → HALT all trading
    drawdown_yellow_size_mult: float = 0.50  # Size multiplier in YELLOW tier
    drawdown_orange_size_mult: float = 0.25  # Size multiplier in ORANGE tier
    drawdown_orange_min_conviction: float = 0.90  # Conviction floor in ORANGE tier
    drawdown_yellow_recovery: float = 0.10   # Recover from YELLOW when within 10% of HWM
    drawdown_orange_recovery: float = 0.15   # Recover from ORANGE when within 15% of HWM
    drawdown_hwm_state_path: str = "data/hwm_state.json"  # Persistent HWM file
    drawdown_halted_file_path: str = "data/HALTED"         # Sentinel file for RED tier

    # ── Conviction-Scaled Position Sizing (Module 4) ──
    position_sizer_enabled: bool = True          # Enable/disable conviction-scaled sizing
    sizer_per_market_budget_pct: float = 0.15    # Full base % (bankroll >= $500)
    sizer_small_bankroll_pct: float = 0.08       # Reduced base % (bankroll < $200)
    sizer_small_bankroll_cap: float = 200.0      # Below: cap mult at 1.0x, use small base %
    sizer_mid_bankroll_cap: float = 500.0        # Below: cap mult at 1.3x, interpolate base %
    sizer_min_order_usd: float = 1.0             # Polymarket minimum order
    sizer_max_order_usd: float = 50.0            # Hard cap per position

    # ── Indicator Confirmation (Phase 2) ──
    indicator_confirmation_enabled: bool = True
    ic_rsi_period: int = 14
    ic_rsi_overbought: float = 70.0
    ic_rsi_oversold: float = 30.0
    ic_macd_fast: int = 12
    ic_macd_slow: int = 26
    ic_macd_signal: int = 9
    ic_ema_fast: int = 5
    ic_ema_slow: int = 15
    ic_momentum_lookback: int = 3
    ic_per_indicator_weight: float = 0.07
    ic_max_positive_adj: float = 0.12
    ic_max_negative_adj: float = 0.15
    ic_min_candles: int = 30

    # ── Candle Feed (Phase 2) ──
    candle_feed_enabled: bool = True
    candle_feed_interval: str = "5m"
    candle_feed_bootstrap_count: int = 100

    # ── Early Exit System (Module 5) ─────────────────────────────────────────────
    early_exit_enabled: bool = True                 # Master enable/disable
    early_exit_poll_interval_secs: float = 5.0      # Poll interval (3-15s)
    early_exit_min_hold_secs: float = 30.0          # Min hold before any exit (0-120s)

    # Take Profit
    tp_enabled: bool = True
    tp_offset: float = 0.10                         # TP = entry + offset ($0.10 default)
    tp_min_net_profit: float = 0.02                 # Min net profit/share after round-trip fees
    tp_conviction_scale: bool = True                # Scale TP by conviction tier

    # Stop Loss
    sl_enabled: bool = True
    sl_offset: float = 0.08                         # SL = entry - offset ($0.08 default)
    sl_time_decay: bool = True                      # Tighten SL near market close
    sl_time_decay_mult: float = 0.5                 # SL mult in final 60s
    sl_time_decay_window_secs: float = 60.0         # Window for SL tightening
    sl_min_price: float = 0.10                      # Never set SL below this price

    # Trailing Stop
    trail_enabled: bool = True
    trail_offset: float = 0.06                      # Sell when price drops this far below peak
    trail_activation: float = 0.04                  # Trail activates after price moves this far above entry
    trail_tighten_near_close: bool = True           # Tighten trail near market close
    trail_tighten_mult: float = 0.6                 # Trail mult in final 60s
    trail_tighten_window_secs: float = 60.0         # Window for trail tightening

    # ── Conviction Scoring ──
    conviction_threshold: float = 0.60     # Min conviction score to enter (0-1)

    # ── Price Source ──
    use_chainlink: bool = True             # True = Chainlink RTDS, False = Binance RTDS
    price_staleness_ms: int = 30000        # Ignore price data older than 30s (chainlink can be slow)

    # ── Dashboard ──
    dashboard_port: int = 8081


STRATEGY = StrategyConfig()

# ─── Logging ─────────────────────────────────────────────────────────────────────

LOG_LEVEL = os.getenv("TARB_LOG_LEVEL", "INFO")
LOG_FILE = os.getenv("TARB_LOG_FILE", "tarb_bot.log")

# ─── Dry Run ─────────────────────────────────────────────────────────────────────

DRY_RUN = os.getenv("TARB_DRY_RUN", "true").lower() == "true"
