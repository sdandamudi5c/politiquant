"""
Tests for study_13f.py — the measurement behind numbers we would publish.

A quiet error here produces a confident, wrong claim on camera, so the fiddly
parts are pinned: measuring from the filing date (not the quarter end), handling
filings that land on non-trading days, and subtracting the benchmark over the
identical window.
"""

import os
import sys
import unittest

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import study_13f as st


def _prices():
    """Daily closes, weekdays only, so weekend filings have to roll forward."""
    idx = pd.bdate_range("2026-01-01", periods=140)
    # ACME doubles over the window; SPY rises 10%; DOWN halves.
    return pd.DataFrame({
        "ACME": pd.Series([100 * (1 + i / 139) for i in range(140)], index=idx),
        "DOWN": pd.Series([100 * (1 - 0.5 * i / 139) for i in range(140)], index=idx),
        "SPY":  pd.Series([400 * (1 + 0.10 * i / 139) for i in range(140)], index=idx),
    })


def _disc(ticker="ACME", filed="2026-01-05", action="new"):
    return {"fund": "F", "manager": "M", "ticker": ticker, "issuer": f"{ticker} INC",
            "filed": filed, "period": "2025-12-31", "action": action, "value": 1000}


class TestPriceLookup(unittest.TestCase):
    def setUp(self):
        self.p = _prices()

    def test_exact_trading_day(self):
        import datetime as dt
        v = st._price_on_or_after(self.p["ACME"], dt.date(2026, 1, 5))
        self.assertIsNotNone(v)

    def test_rolls_forward_from_a_weekend(self):
        """13F filing dates fall on weekends and holidays."""
        import datetime as dt
        sat = st._price_on_or_after(self.p["ACME"], dt.date(2026, 1, 3))   # Saturday
        mon = st._price_on_or_after(self.p["ACME"], dt.date(2026, 1, 5))   # Monday
        self.assertEqual(sat, mon)

    def test_after_the_data_ends_returns_none(self):
        import datetime as dt
        self.assertIsNone(st._price_on_or_after(self.p["ACME"], dt.date(2030, 1, 1)))


class TestMeasure(unittest.TestCase):
    def setUp(self):
        self.p = _prices()

    def test_excess_return_subtracts_the_benchmark(self):
        rows = st.measure([_disc()], self.p, horizons=(90,))
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertGreater(r["ret_90"], 0)
        # ACME climbs faster than SPY, so excess must be positive and smaller
        self.assertGreater(r["excess_90"], 0)
        self.assertLess(r["excess_90"], r["ret_90"])

    def test_a_loser_is_reported_as_a_loss(self):
        rows = st.measure([_disc("DOWN")], self.p, horizons=(90,))
        self.assertLess(rows[0]["ret_90"], 0)
        self.assertLess(rows[0]["excess_90"], rows[0]["ret_90"])   # SPY rose, so worse

    def test_unknown_ticker_is_skipped_not_zeroed(self):
        self.assertEqual(st.measure([_disc("NOPE")], self.p, horizons=(90,)), [])

    def test_horizon_beyond_the_data_is_none_not_dropped(self):
        rows = st.measure([_disc(filed="2026-01-05")], self.p, horizons=(30, 3650))
        self.assertIsNotNone(rows[0]["ret_30"])
        self.assertIsNone(rows[0]["ret_3650"])

    def test_measures_from_the_filing_date_not_the_period(self):
        """The period ended earlier; crediting that return would be fiction."""
        early = st.measure([_disc(filed="2026-01-05")], self.p, horizons=(30,))[0]
        late = st.measure([_disc(filed="2026-04-01")], self.p, horizons=(30,))[0]
        self.assertNotEqual(early["ret_30"], late["ret_30"])


class TestStats(unittest.TestCase):
    def test_reports_median_mean_and_win_rate(self):
        s = st._stats([10.0, -5.0, 2.0, 100.0])
        self.assertEqual(s["n"], 4)
        self.assertEqual(s["median"], 6.0)
        self.assertEqual(s["win_rate"], 75.0)
        self.assertEqual(s["best"], 100.0)
        self.assertEqual(s["worst"], -5.0)

    def test_ignores_missing_values(self):
        self.assertEqual(st._stats([None, 4.0, None])["n"], 1)

    def test_empty_is_safe(self):
        self.assertEqual(st._stats([]), {"n": 0})
        self.assertEqual(st._stats([None, None]), {"n": 0})

    def test_median_resists_one_huge_winner(self):
        """Why the report leads with the median, not the mean."""
        s = st._stats([-1.0, -1.0, -1.0, 500.0])
        self.assertLess(s["median"], 0)
        self.assertGreater(s["mean"], 0)


class TestSummarise(unittest.TestCase):
    def test_splits_by_action_and_manager(self):
        rows = [
            {"manager": "A", "action": "new", "ret_90": 5.0, "excess_90": 2.0},
            {"manager": "B", "action": "added", "ret_90": -5.0, "excess_90": -8.0},
        ]
        s = st.summarise(rows, horizons=(90,))
        self.assertEqual(s["n_disclosures"], 2)
        self.assertEqual(s["horizons"][90]["by_action"]["new"]["n"], 1)
        self.assertEqual(s["horizons"][90]["by_manager"]["B"]["median"], -8.0)

    def test_empty_study_does_not_crash(self):
        s = st.summarise([], horizons=(90,))
        self.assertEqual(s["n_disclosures"], 0)
        self.assertEqual(s["horizons"][90]["raw"], {"n": 0})


if __name__ == "__main__":
    unittest.main()
