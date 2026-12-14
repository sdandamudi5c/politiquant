"""
Tests for rate-limit handling in fundamentals.py.

Regression tests for a real incident: a full-market scan tripped Yahoo's rate
limit, and because `t.info` raised inside a bare `except: info = {}`, every
throttled stock became a record with current_price=None and error=None. Those
were then CACHED FOR 24 HOURS, so 7,164 of 7,188 cached stocks held no data,
and the daily job skipped them silently while reporting "0 errors".

What must stay true:
  1. A rate-limit failure is recorded as an error, not swallowed.
  2. A failed fetch is NEVER written to the cache.
  3. A successful fetch still caches normally.
  4. Consecutive rate limits trip a breaker so a scan can stop early.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fundamentals


class YFRateLimitError(Exception):
    """Stand-in for yfinance's own class — detection is by name/message."""


import pandas as pd


class FakeTicker:
    """
    Minimal yf.Ticker whose .info raises or returns a payload.
    Every other attribute yields empty-but-correctly-typed data, so the real
    fetch_fundamentals code path runs to completion instead of erroring on a
    stub (which would mask the behaviour under test).
    """

    _EMPTY_DF_ATTRS = {"history", "income_stmt", "cashflow", "balance_sheet",
                       "upgrades_downgrades", "earnings_history", "quarterly_income_stmt",
                       "financials", "quarterly_financials"}

    def __init__(self, info=None, raises=None):
        self._info, self._raises = info or {}, raises

    @property
    def info(self):
        if self._raises:
            raise self._raises
        return self._info

    @property
    def news(self):
        return []

    @property
    def calendar(self):
        return {}

    def __getattr__(self, name):
        if name in self._EMPTY_DF_ATTRS:
            def _df(*a, **k):
                return pd.DataFrame()
            # yfinance exposes some of these as properties, some as methods;
            # return an object that works either way.
            return _CallableDF()
        def _empty(*a, **k):
            return None
        return _empty


class _CallableDF(pd.DataFrame):
    """An empty DataFrame that is also callable, for attrs accessed both ways."""

    def __call__(self, *args, **kwargs):
        return pd.DataFrame()


class RateLimitTestCase(unittest.TestCase):
    def setUp(self):
        fundamentals.reset_rate_limit()
        self.saved = []
        patcher = patch.object(fundamentals, "_save_cache",
                               side_effect=lambda tk, res: self.saved.append((tk, res)))
        self.addCleanup(patcher.stop)
        patcher.start()
        # Always miss the read caches so each call does a "fetch".
        for name in ("_load_cache",):
            if hasattr(fundamentals, name):
                p = patch.object(fundamentals, name, return_value=None)
                self.addCleanup(p.stop)
                p.start()
        fundamentals._MEM_CACHE.clear()

    def _fetch(self, ticker, raises=None, info=None):
        with patch.object(fundamentals.yf, "Ticker",
                          return_value=FakeTicker(info=info, raises=raises)):
            return fundamentals.fetch_fundamentals(ticker, use_finnhub=False)


class TestDetection(unittest.TestCase):
    def test_recognises_rate_limit_errors(self):
        for exc in (YFRateLimitError("Too Many Requests. Rate limited."),
                    Exception("HTTP Error 429: Too Many Requests"),
                    Exception("rate limited, try later")):
            self.assertTrue(fundamentals.is_rate_limit_error(exc), exc)

    def test_ignores_unrelated_errors(self):
        for exc in (ValueError("no such ticker"), Exception("connection reset")):
            self.assertFalse(fundamentals.is_rate_limit_error(exc), exc)


class TestFailuresAreNotCached(RateLimitTestCase):
    def test_rate_limited_fetch_is_flagged_and_not_cached(self):
        res = self._fetch("AMZN", raises=YFRateLimitError("Too Many Requests"))
        self.assertEqual(res["error"], "rate_limited")
        self.assertIsNone(res["current_price"])
        self.assertEqual(self.saved, [], "a throttled fetch must never be cached")

    def test_other_failure_is_flagged_and_not_cached(self):
        res = self._fetch("ZZZZ", raises=RuntimeError("boom"))
        self.assertIn("boom", res["error"])
        self.assertEqual(self.saved, [])

    def test_successful_fetch_is_cached(self):
        res = self._fetch("AAPL", info={"currentPrice": 123.4, "longName": "Apple"})
        self.assertEqual(res["current_price"], 123.4)
        self.assertIsNone(res["error"])
        self.assertEqual([t for t, _ in self.saved], ["AAPL"])

    def test_empty_info_without_error_still_caches(self):
        """A genuinely data-less ticker (delisted) is cached, so we stop refetching."""
        res = self._fetch("DEAD", info={})
        self.assertIsNone(res["current_price"])
        self.assertIsNone(res["error"])
        self.assertEqual([t for t, _ in self.saved], ["DEAD"])


class TestCircuitBreaker(RateLimitTestCase):
    def test_streak_trips_then_resets_on_success(self):
        self.assertFalse(fundamentals.is_rate_limited())
        for i in range(fundamentals.RATE_LIMIT_TRIP):
            self._fetch(f"T{i}", raises=YFRateLimitError("Too Many Requests"))
        self.assertTrue(fundamentals.is_rate_limited())
        self.assertEqual(fundamentals.rate_limit_streak(), fundamentals.RATE_LIMIT_TRIP)

        self._fetch("AAPL", info={"currentPrice": 10.0})
        self.assertFalse(fundamentals.is_rate_limited())
        self.assertEqual(fundamentals.rate_limit_streak(), 0)

    def test_non_rate_limit_errors_do_not_trip_it(self):
        for i in range(fundamentals.RATE_LIMIT_TRIP + 5):
            self._fetch(f"T{i}", raises=RuntimeError("connection reset"))
        self.assertFalse(fundamentals.is_rate_limited())


if __name__ == "__main__":
    unittest.main()
