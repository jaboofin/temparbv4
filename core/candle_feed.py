"""
GRIDPHANTOM-TARB: Candle Feed
===============================
Provides OHLC candle data for the indicator confirmation module.

Strategy (Option C from roadmap):
  - Bootstrap: Pull 100 candles from Binance REST API on startup
  - Maintain: Update latest candle from RTDS ticks in real-time
  - Expose: List of close prices for indicator analysis

Supports multiple assets (BTC, ETH, SOL) and timeframes (1m, 5m, 15m).
"""

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional

logger = logging.getLogger("tarb.candle_feed")

# Binance kline intervals
BINANCE_INTERVALS = {"1m": "1m", "5m": "5m", "15m": "15m"}
BINANCE_SYMBOLS = {"btc": "BTCUSDT", "eth": "ETHUSDT", "sol": "SOLUSDT"}
BINANCE_KLINE_URL = "https://api.binance.com/api/v3/klines"


@dataclass
class Candle:
    """Simple OHLC candle."""
    open: float
    high: float
    low: float
    close: float
    timestamp: float  # open time in seconds
    volume: float = 0.0
    closed: bool = True  # False if this is the current in-progress candle


@dataclass
class CandleFeedConfig:
    """Configuration for candle feed."""
    interval: str = "5m"                # Candle interval for indicators
    max_candles: int = 100              # How many candles to keep in buffer
    bootstrap_count: int = 100          # How many candles to pull on startup
    enabled: bool = True


class AssetCandleBuffer:
    """Manages candle buffer for a single asset."""

    def __init__(self, asset: str, config: CandleFeedConfig):
        self.asset = asset
        self.config = config
        self.candles: deque = deque(maxlen=config.max_candles)
        self._current_candle: Optional[Candle] = None
        self._current_candle_ts: float = 0.0
        self._interval_secs = self._parse_interval(config.interval)
        self.bootstrapped: bool = False

    @staticmethod
    def _parse_interval(interval: str) -> int:
        """Convert interval string to seconds."""
        if interval.endswith("m"):
            return int(interval[:-1]) * 60
        elif interval.endswith("h"):
            return int(interval[:-1]) * 3600
        return 300  # default 5m

    def add_bootstrap_candles(self, candles: List[Candle]) -> None:
        """Add candles from Binance REST bootstrap."""
        for c in candles:
            self.candles.append(c)
        self.bootstrapped = True
        logger.info(f"[CANDLES] {self.asset}: bootstrapped {len(candles)} candles")

    def on_tick(self, price: float, timestamp_ms: int) -> None:
        """
        Update candle buffer from an RTDS tick.
        Creates/updates the current in-progress candle.
        """
        ts_secs = timestamp_ms / 1000.0
        candle_start = int(ts_secs // self._interval_secs) * self._interval_secs

        if self._current_candle is None or candle_start > self._current_candle_ts:
            # New candle period — close previous and start new
            if self._current_candle is not None:
                self._current_candle.closed = True
                self.candles.append(self._current_candle)

            self._current_candle = Candle(
                open=price, high=price, low=price, close=price,
                timestamp=candle_start, closed=False,
            )
            self._current_candle_ts = candle_start
        else:
            # Update current candle
            self._current_candle.high = max(self._current_candle.high, price)
            self._current_candle.low = min(self._current_candle.low, price)
            self._current_candle.close = price

    def get_closes(self, count: Optional[int] = None) -> List[float]:
        """
        Get list of close prices for indicator analysis.
        Includes closed candles + current candle's close.
        """
        closes = [c.close for c in self.candles]
        if self._current_candle is not None:
            closes.append(self._current_candle.close)
        if count:
            return closes[-count:]
        return closes

    def get_candle_count(self) -> int:
        """Total candles including current in-progress."""
        return len(self.candles) + (1 if self._current_candle else 0)


class CandleFeed:
    """
    Multi-asset candle feed with Binance bootstrap and RTDS tick maintenance.

    Usage:
        feed = CandleFeed(config)
        await feed.bootstrap(["btc", "eth", "sol"])
        # Then on each RTDS tick:
        feed.on_tick("btc", price, timestamp_ms)
        # Get closes for indicator analysis:
        closes = feed.get_closes("btc")
    """

    def __init__(self, config: Optional[CandleFeedConfig] = None):
        self.config = config or CandleFeedConfig()
        self._buffers: Dict[str, AssetCandleBuffer] = {}

    def _get_buffer(self, asset: str) -> AssetCandleBuffer:
        if asset not in self._buffers:
            self._buffers[asset] = AssetCandleBuffer(asset, self.config)
        return self._buffers[asset]

    async def bootstrap(self, assets: List[str]) -> None:
        """Pull initial candle history from Binance REST API for all assets."""
        if not self.config.enabled:
            return

        try:
            import aiohttp
        except ImportError:
            logger.error("[CANDLES] aiohttp not available for bootstrap")
            return

        async with aiohttp.ClientSession() as session:
            for asset in assets:
                symbol = BINANCE_SYMBOLS.get(asset)
                if not symbol:
                    logger.warning(f"[CANDLES] No Binance symbol for {asset}")
                    continue

                interval = BINANCE_INTERVALS.get(self.config.interval, self.config.interval)
                try:
                    params = {
                        "symbol": symbol,
                        "interval": interval,
                        "limit": self.config.bootstrap_count,
                    }
                    async with session.get(BINANCE_KLINE_URL, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        if resp.status != 200:
                            logger.error(f"[CANDLES] Binance API error for {asset}: {resp.status}")
                            continue
                        data = await resp.json()

                    candles = []
                    for k in data:
                        # Binance kline format: [open_time, open, high, low, close, volume, ...]
                        candles.append(Candle(
                            open=float(k[1]),
                            high=float(k[2]),
                            low=float(k[3]),
                            close=float(k[4]),
                            timestamp=float(k[0]) / 1000.0,
                            volume=float(k[5]),
                            closed=True,
                        ))

                    # Drop the last candle if it's still in progress
                    if candles and time.time() - candles[-1].timestamp < self._get_buffer(asset)._interval_secs:
                        candles = candles[:-1]

                    buf = self._get_buffer(asset)
                    buf.add_bootstrap_candles(candles)
                    logger.info(
                        f"[CANDLES] {asset.upper()}: {len(candles)} x {self.config.interval} candles "
                        f"from Binance (latest close: ${candles[-1].close:,.2f})" if candles else
                        f"[CANDLES] {asset.upper()}: no candles returned"
                    )

                except Exception as e:
                    logger.error(f"[CANDLES] Bootstrap failed for {asset}: {e}")

    def on_tick(self, asset: str, price: float, timestamp_ms: int) -> None:
        """Feed an RTDS price tick to maintain the current candle."""
        if not self.config.enabled:
            return
        buf = self._get_buffer(asset)
        buf.on_tick(price, timestamp_ms)

    def get_closes(self, asset: str, count: Optional[int] = None) -> List[float]:
        """Get close prices for indicator analysis."""
        buf = self._buffers.get(asset)
        if not buf:
            return []
        return buf.get_closes(count)

    def is_ready(self, asset: str, min_candles: int = 30) -> bool:
        """Check if we have enough candle data for analysis."""
        buf = self._buffers.get(asset)
        if not buf:
            return False
        return buf.get_candle_count() >= min_candles

    def get_status(self) -> dict:
        """Get status summary for all assets."""
        return {
            asset: {
                "candles": buf.get_candle_count(),
                "bootstrapped": buf.bootstrapped,
                "latest_close": buf.get_closes()[-1] if buf.get_closes() else None,
            }
            for asset, buf in self._buffers.items()
        }
