# GRIDPHANTOM-TARB v2.0

**Temporal Arbitrage Bot for Polymarket Crypto Markets**

Exploits price lag between Chainlink RTDS oracle data and Polymarket odds on BTC, ETH, SOL Up/Down binary markets across 5-minute and 15-minute timeframes. v2.0 adds a hybrid signal engine that validates sigmoid-derived conviction with 4 technical indicators before execution.

---

## How It Works

Polymarket's crypto Up/Down markets resolve based on whether the Chainlink oracle price at window close is above or below the opening anchor. When the oracle confirms a directional move mid-window but the market odds haven't repriced yet, that's the edge.

Every 2 seconds, TARB:

1. Streams real-time BTC, ETH, SOL prices from Chainlink RTDS via WebSocket
2. Tracks anchor prices at each 5m/15m interval boundary
3. Computes price movement from anchor in basis points
4. Detects lag between oracle-implied fair value and current Polymarket odds
5. Scores conviction via calibrated sigmoid (move size + edge + time + price factors)
6. **[v2.0]** Adjusts conviction with 4 technical indicators (RSI, MACD, Momentum, EMA Cross)
7. Passes through 6 protection gates before execution
8. Executes directional bet via Polymarket CLOB (FOK with GTC fallback)
9. Auto-resolves on market expiry

## v2.0 — What Changed

The core innovation in v2.0 is the **hybrid signal engine**. TARB v1.x used sigmoid conviction alone — a single-variable score based on price move magnitude and odds lag. v2.0 keeps the sigmoid as the speed advantage (detecting the lag window fast) but adds a quality filter that adjusts conviction based on whether the broader market technicals agree with the proposed direction.

**Live results (March 8, 2026):** First indicator-rescued trade was a BTC 15m UP signal at 0.550 sigmoid conviction — below the 0.60 threshold, old TARB would have skipped it. 3/4 indicators agreed, boosting conviction to 0.670. It executed at $0.53 and resolved as a WIN at +$2.23. That's pure Phase 2 alpha — money the v1.x system would have left on the table.

---

## Protection Modules

| Module | Priority | What It Does |
|--------|----------|-------------|
| **M1 — Regime Filter** | P0-CRIT | Classifies market as TRENDING / CHOPPY / UNKNOWN using Directional Consistency Ratio + Normalized Range. Only trades during TRENDING. CHOPPY is never overridden. UNKNOWN requires 0.95+ conviction to override. ~15 min cold-start warmup for baseline volatility. |
| **M2 — Exposure Cap** | P1-HIGH | 5-check pre-trade gate: total positions (max 4), same-direction cap (max 3), per-asset limit (max 2), directional USD cap ($150), correlation lockout timer (30s after first correlated entry). Prevents hidden concentration risk during broad crypto moves. |
| **M3 — Drawdown Guard** | P1-HIGH | 3-tier escalation from persisted high-water mark. YELLOW (15% drawdown): size to 50%. ORANGE (25%): size to 25%, min conviction floor 0.90. RED (40%): HALT all trading, write sentinel file, require manual --acknowledge-drawdown to resume. HWM survives restarts via data/hwm_state.json. |
| **M4 — Position Sizer** | P2-MED | Replaces flat Kelly with 5-tier conviction multipliers (0.5x Marginal through 1.6x Extreme). Bankroll-aware: <$200 caps at 1.0x with 8% base, $200-500 caps at 1.3x with interpolated base, >$500 unlocks full 1.6x at 15% base. Stacks with M3 drawdown multiplier. |
| **Phase 2 — Indicator Confirmation** | P2-MED | 4 technical indicators (RSI, MACD, Momentum, EMA Cross) adjust sigmoid conviction +/-0.15. Each agreeing indicator adds up to +0.07, each disagreeing subtracts up to -0.07. Capped at +0.12 positive, -0.15 negative. Rescues quality signals the sigmoid underscores; penalizes signals where technicals fight the direction. |
| **Phase 2 — Candle Feed** | P2-MED | Bootstraps 100 candles per asset from Binance REST API on startup (~350ms each). Maintains current candle in real-time from RTDS ticks. Feeds close prices to indicator confirmation module. |

---

## Signal Flow

```
RTDS price tick received
    |
    v
[M1] Regime Filter ---- CHOPPY? --> SKIP (no override)
    |                    UNKNOWN? --> need 0.95+ to override (checked later)
    | TRENDING
    v
Price move from anchor >= 15 bps?
    |
    v
Direction: UP (positive move) or DOWN (negative move)
    |
    v
Market price within tradeable bounds (0.30 - 0.70)?
    |
    v
Lag detection: oracle fair value vs market price + temporal staleness
    |
    v
Edge check: lag > breakeven after Polymarket fees?
    |
    v
Sigmoid conviction scored (move + edge + time + price factors)
    |
    v
[Phase 2] Indicator confirmation adjusts conviction +/- 0.15
    |
    v
Conviction >= 0.60 threshold?
    |
    v
[M1] UNKNOWN override check (need 0.95 if regime unclear)
    |
    v
[M2] Exposure cap: 5-check gate (positions, direction, asset, USD, lockout)
    |
    v
[M3] Drawdown guard: halted? confidence floor? size multiplier?
    |
    v
[M4] Position sizer: conviction tier * bankroll tier * drawdown mult
    |
    v
Execute order (FOK --> GTC fallback --> phantom fill detection)
    |
    v
[Phase 2] Candle feed updated with new tick
    |
    v
Resolution on market expiry --> update bankroll --> update drawdown guard
```

---

## Quickstart

```bash
# Environment variables
export POLY_PRIVATE_KEY="your_private_key"
export POLY_FUNDER_ADDRESS="0xYourFunderAddress"
export POLY_SIGNATURE_TYPE=1

# Dry run first (recommended)
python tarb_bot.py --dry-run --bankroll 100

# Live trading
python tarb_bot.py --live --bankroll 65

# Specific assets and timeframes
python tarb_bot.py --live --bankroll 65 --assets btc,eth,sol --timeframes 15m,5m

# Aggressive mode (lower thresholds for testing)
python tarb_bot.py --dry-run --bankroll 100 --aggressive

# Resume after RED drawdown halt
python tarb_bot.py --live --bankroll 65 --acknowledge-drawdown
```

## CLI Flags

| Flag | Default | Description |
|------|---------|-------------|
| `--bankroll` | 100.0 | Starting bankroll in USDC |
| `--dry-run` | on | Simulate trades (default) |
| `--live` | off | Enable real trading (requires env keys) |
| `--assets` | btc,eth,sol | Comma-separated assets to trade |
| `--timeframes` | 5m,15m | Comma-separated market timeframes |
| `--bet-size` | -- | Override base bet size (USD) |
| `--max-bet` | -- | Override max bet size (USD) |
| `--min-move` | -- | Override min price move (basis points) |
| `--min-conviction` | -- | Override min conviction threshold (0-1) |
| `--daily-limit` | -- | Override daily loss limit (USD) |
| `--aggressive` | off | Lower all thresholds for testing |
| `--acknowledge-drawdown` | off | Resume trading after RED tier halt |
| `--no-drawdown-guard` | off | Disable drawdown guard (not recommended) |
| `--log-level` | INFO | Logging verbosity (DEBUG / INFO / WARNING) |

---

## Project Structure

```
gridphantom-tarb/
|
|-- tarb_bot.py                     Main orchestrator: signal detection, execution loop
|-- README.md                       This file
|
|-- config/
|   +-- settings.py                 All tunable params, fee formulas, RTDS endpoints
|
|-- core/
|   |-- price_stream.py             Chainlink RTDS WebSocket (BTC, ETH, SOL)
|   |-- tarb_client.py              Polymarket CLOB client (orders, fills, market discovery)
|   |-- tarb_tracker.py             Position tracking, P&L, session/daily stats
|   |-- dashboard.py                WebSocket dashboard server (dark theme)
|   |-- regime_filter.py            M1: Market regime classification (DCR + NR)
|   |-- exposure_manager.py         M2: Cross-asset exposure cap (5-check gate)
|   |-- drawdown_guard.py           M3: Cumulative drawdown kill switch (3-tier HWM)
|   |-- position_sizer.py           M4: Conviction-scaled position sizing
|   |-- indicator_confirmation.py   Phase 2: 4-indicator conviction adjustment
|   +-- candle_feed.py              Phase 2: Binance bootstrap + RTDS tick candles
|
|-- data/
|   |-- hwm_state.json              Persistent high-water mark (M3, survives restarts)
|   +-- HALTED                      RED tier sentinel file (M3, created on halt)
|
|-- logs/
|   +-- tarb_bot.log                Runtime log (all signals, trades, resolutions)
|
+-- tests/
    |-- test_regime_filter.py       44 tests
    |-- test_exposure_manager.py    40 tests
    |-- test_drawdown_guard.py      73 tests
    |-- test_position_sizer.py      53 tests
    |-- test_indicator_confirmation.py  44 tests
    +-- test_candle_feed.py         19 tests
                                    --------
                                    273 total
```

---

## Key Configuration

All parameters live in `config/settings.py` inside the `StrategyConfig` dataclass.

**Entry thresholds:**
- `min_price_move_bps: 15.0` -- minimum oracle move from anchor to consider (basis points)
- `min_odds_lag_cents: 0.04` -- minimum mispricing between oracle fair value and market price
- `conviction_threshold: 0.60` -- minimum conviction score to execute a trade

**Position sizing (M4):**
- `sizer_small_bankroll_pct: 0.08` -- 8% base for bankrolls under $200
- `sizer_per_market_budget_pct: 0.15` -- 15% base for bankrolls over $500
- `sizer_max_order_usd: 50.0` -- hard cap per position regardless of bankroll

**Drawdown guard (M3):**
- YELLOW at 15% from HWM -- position size cut to 50%
- ORANGE at 25% from HWM -- size cut to 25%, minimum conviction raised to 0.90
- RED at 40% from HWM -- all trading halted, manual restart required

**Indicator confirmation (Phase 2):**
- `ic_per_indicator_weight: 0.07` -- max conviction adjustment per indicator
- `ic_max_positive_adj: 0.12` -- cap on total positive boost from indicator agreement
- `ic_max_negative_adj: 0.15` -- cap on total negative penalty from indicator disagreement

**Sizing examples at $65 bankroll (small tier, 8% base):**

| Conviction | Tier | Base | Multiplier | Drawdown | Trade Size |
|------------|------|------|------------|----------|------------|
| 0.67 | Marginal | $5.20 | 0.5x | GREEN 1.0x | $2.60 |
| 0.79 | Standard | $5.20 | 0.75x | GREEN 1.0x | $3.90 |
| 0.85 | High | $5.20 | 1.0x | GREEN 1.0x | $5.20 |
| 0.85 | High | $5.20 | 1.0x | YELLOW 0.5x | $2.60 |

---

## Dashboard

Web dashboard at `http://localhost:8081` (port configurable in settings.py).

Displays: live asset prices with regime badges (TRENDING/CHOPPY/UNKNOWN), signal evaluation table, trade history with P&L, drawdown tier indicator, open positions, session statistics.

Connect via any browser. Reconnects automatically if the page is refreshed.

---

## Monitoring the Indicator Engine

The Phase 2 hybrid engine logs every conviction adjustment. Watch in real-time:

```bash
# PowerShell
Select-String "\[INDICATORS\]" tarb_bot.log -Tail 20

# Linux/Mac
grep "\[INDICATORS\]" tarb_bot.log | tail -20
```

Example output:
```
[INDICATORS] UP conv=0.550 -> 0.670 (adj=+0.120, agree=3, disagree=1, neutral=0)
[INDICATORS] DOWN conv=0.291 -> 0.180 (adj=-0.111, agree=1, disagree=3, neutral=0)
```

The first line shows a signal rescued by indicator agreement (would have been skipped at 0.550). The second shows a signal correctly penalized (technicals fighting the proposed direction).

To compare signals and resolutions:
```bash
# All trading activity
Select-String "SIGNAL:|FILLED|WIN|LOSS|\[INDICATORS\]" tarb_bot.log

# Just results
Select-String "WIN|LOSS" tarb_bot.log
```

---

## Test Suite

```bash
# Run everything (273 tests)
python -m pytest tests/ -v

# Individual modules
python -m pytest tests/test_regime_filter.py -v          # 44 tests
python -m pytest tests/test_exposure_manager.py -v       # 40 tests
python -m pytest tests/test_drawdown_guard.py -v         # 73 tests
python -m pytest tests/test_position_sizer.py -v         # 53 tests
python -m pytest tests/test_indicator_confirmation.py -v # 44 tests
python -m pytest tests/test_candle_feed.py -v            # 19 tests
```

---

## Fee Model

TARB uses the exact Polymarket taker fee formula:

```
fee = price * (1 - price) * 0.0625
```

Fee peaks at 1.5625% when price = 0.50 and drops toward 0 at price extremes. All entry signals are gated on net edge exceeding breakeven after fees. The calibrated sigmoid fair value model (RMSE=0.019 vs actual Polymarket pricing) determines oracle-implied probability, and the lag between that and market price must exceed the fee cost for a trade to be considered.

---

## Version History

| Version | Date | Changes |
|---------|------|---------|
| v1.0 | Feb 2026 | Initial TARB: sigmoid conviction, FOK-to-GTC fallback, fee-aware entry, phantom fill detection |
| v1.1 | Feb 2026 | M1 Regime Filter (DCR + NR classification), M2 Cross-Asset Exposure Cap (5-check gate + correlation lockout) |
| v1.2 | Feb 2026 | M3 Cumulative Drawdown Guard (3-tier HWM escalation), M4 Conviction-Scaled Position Sizing (bankroll-tiered) |
| **v2.0** | **Mar 2026** | **Phase 2: Hybrid signal engine -- indicator confirmation (RSI, MACD, Momentum, EMA Cross) + Binance candle feed bootstrap. First live indicator-rescued trade: BTC 15m UP, 0.550 sigmoid boosted to 0.670 by 3/4 indicator agreement, won +$2.23.** |

---

## Related Projects

- **SimpleDirect (BTC-Directional)** -- Clock-synced directional bot using multi-signal weighted strategy. Source of the indicator engine extracted for TARB v2.0. Running M1/M3/M4 protections ported from TARB.
- **GRIDPHANTOM Dashboard** -- Planned unified tabbed dashboard for both bots (Phase 3).

---

*GRIDPHANTOM-TARB v2.0 | March 2026 | Confidential*
