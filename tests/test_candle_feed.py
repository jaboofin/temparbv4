"""
Test Suite for TARB Candle Feed
================================
Tests tick-to-candle aggregation, bootstrap loading, and close extraction.
(Bootstrap from Binance REST is tested separately via integration tests.)
"""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.candle_feed import CandleFeed, CandleFeedConfig, Candle, AssetCandleBuffer


# ============================================================================
# 1. CANDLE BUFFER BASICS (6 tests)
# ============================================================================

class TestCandleBuffer(unittest.TestCase):

    def _make_buffer(self, interval="5m"):
        config = CandleFeedConfig(interval=interval)
        return AssetCandleBuffer("btc", config)

    def test_tick_creates_candle(self):
        buf = self._make_buffer()
        ts = int(time.time() * 1000)
        buf.on_tick(90000.0, ts)
        self.assertEqual(buf.get_candle_count(), 1)

    def test_ticks_in_same_period_update_candle(self):
        buf = self._make_buffer()
        base_ts = int(time.time() // 300) * 300 * 1000  # Current 5m boundary
        buf.on_tick(90000.0, base_ts + 1000)
        buf.on_tick(90100.0, base_ts + 2000)
        buf.on_tick(89900.0, base_ts + 3000)
        buf.on_tick(90050.0, base_ts + 4000)
        self.assertEqual(buf.get_candle_count(), 1)
        closes = buf.get_closes()
        self.assertEqual(closes[-1], 90050.0)

    def test_new_period_closes_previous(self):
        buf = self._make_buffer()
        # Period 1
        base_ts = 1000000 * 300 * 1000  # Some 5m boundary
        buf.on_tick(90000.0, base_ts + 1000)
        buf.on_tick(90100.0, base_ts + 2000)
        # Period 2 (next 5m)
        buf.on_tick(90200.0, base_ts + 300 * 1000 + 1000)
        self.assertEqual(buf.get_candle_count(), 2)  # 1 closed + 1 current

    def test_high_low_tracked(self):
        buf = self._make_buffer()
        ts = int(time.time() // 300) * 300 * 1000
        buf.on_tick(90000.0, ts + 1000)
        buf.on_tick(90500.0, ts + 2000)  # High
        buf.on_tick(89500.0, ts + 3000)  # Low
        buf.on_tick(90100.0, ts + 4000)
        self.assertEqual(buf._current_candle.high, 90500.0)
        self.assertEqual(buf._current_candle.low, 89500.0)
        self.assertEqual(buf._current_candle.open, 90000.0)
        self.assertEqual(buf._current_candle.close, 90100.0)

    def test_bootstrap_candles_loaded(self):
        buf = self._make_buffer()
        candles = [
            Candle(open=90000, high=90100, low=89900, close=90050, timestamp=i * 300.0)
            for i in range(50)
        ]
        buf.add_bootstrap_candles(candles)
        self.assertTrue(buf.bootstrapped)
        self.assertEqual(len(buf.candles), 50)

    def test_get_closes_includes_current(self):
        buf = self._make_buffer()
        candles = [Candle(open=100, high=101, low=99, close=100+i, timestamp=i*300.0) for i in range(5)]
        buf.add_bootstrap_candles(candles)
        ts = int(time.time() // 300) * 300 * 1000
        buf.on_tick(200.0, ts + 1000)
        closes = buf.get_closes()
        self.assertEqual(len(closes), 6)  # 5 bootstrap + 1 current
        self.assertEqual(closes[-1], 200.0)


# ============================================================================
# 2. CANDLE FEED MULTI-ASSET (5 tests)
# ============================================================================

class TestCandleFeedMultiAsset(unittest.TestCase):

    def test_separate_buffers_per_asset(self):
        feed = CandleFeed(CandleFeedConfig())
        ts = int(time.time() * 1000)
        feed.on_tick("btc", 90000.0, ts)
        feed.on_tick("eth", 3200.0, ts)
        btc_closes = feed.get_closes("btc")
        eth_closes = feed.get_closes("eth")
        self.assertEqual(btc_closes[-1], 90000.0)
        self.assertEqual(eth_closes[-1], 3200.0)

    def test_unknown_asset_returns_empty(self):
        feed = CandleFeed(CandleFeedConfig())
        self.assertEqual(feed.get_closes("doge"), [])

    def test_is_ready_false_without_data(self):
        feed = CandleFeed(CandleFeedConfig())
        self.assertFalse(feed.is_ready("btc"))

    def test_is_ready_after_bootstrap(self):
        feed = CandleFeed(CandleFeedConfig())
        buf = feed._get_buffer("btc")
        candles = [Candle(open=100, high=101, low=99, close=100, timestamp=i*300.0) for i in range(50)]
        buf.add_bootstrap_candles(candles)
        self.assertTrue(feed.is_ready("btc", min_candles=30))

    def test_get_status(self):
        feed = CandleFeed(CandleFeedConfig())
        ts = int(time.time() * 1000)
        feed.on_tick("btc", 90000.0, ts)
        status = feed.get_status()
        self.assertIn("btc", status)
        self.assertEqual(status["btc"]["candles"], 1)


# ============================================================================
# 3. INTERVAL PARSING (3 tests)
# ============================================================================

class TestIntervalParsing(unittest.TestCase):

    def test_5m(self):
        buf = AssetCandleBuffer("btc", CandleFeedConfig(interval="5m"))
        self.assertEqual(buf._interval_secs, 300)

    def test_15m(self):
        buf = AssetCandleBuffer("btc", CandleFeedConfig(interval="15m"))
        self.assertEqual(buf._interval_secs, 900)

    def test_1m(self):
        buf = AssetCandleBuffer("btc", CandleFeedConfig(interval="1m"))
        self.assertEqual(buf._interval_secs, 60)


# ============================================================================
# 4. GET CLOSES WITH COUNT (3 tests)
# ============================================================================

class TestGetClosesCount(unittest.TestCase):

    def test_get_last_n_closes(self):
        feed = CandleFeed(CandleFeedConfig())
        buf = feed._get_buffer("btc")
        candles = [Candle(open=100, high=101, low=99, close=100+i, timestamp=i*300.0) for i in range(50)]
        buf.add_bootstrap_candles(candles)
        closes = feed.get_closes("btc", count=10)
        self.assertEqual(len(closes), 10)

    def test_count_larger_than_available(self):
        feed = CandleFeed(CandleFeedConfig())
        buf = feed._get_buffer("btc")
        candles = [Candle(open=100, high=101, low=99, close=100, timestamp=i*300.0) for i in range(5)]
        buf.add_bootstrap_candles(candles)
        closes = feed.get_closes("btc", count=100)
        self.assertEqual(len(closes), 5)

    def test_count_none_returns_all(self):
        feed = CandleFeed(CandleFeedConfig())
        buf = feed._get_buffer("btc")
        candles = [Candle(open=100, high=101, low=99, close=100, timestamp=i*300.0) for i in range(50)]
        buf.add_bootstrap_candles(candles)
        closes = feed.get_closes("btc")
        self.assertEqual(len(closes), 50)


# ============================================================================
# 5. DISABLED FEED (2 tests)
# ============================================================================

class TestDisabledFeed(unittest.TestCase):

    def test_disabled_tick_no_op(self):
        feed = CandleFeed(CandleFeedConfig(enabled=False))
        feed.on_tick("btc", 90000.0, int(time.time() * 1000))
        self.assertEqual(feed.get_closes("btc"), [])

    def test_disabled_ready_false(self):
        feed = CandleFeed(CandleFeedConfig(enabled=False))
        self.assertFalse(feed.is_ready("btc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
