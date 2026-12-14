"""
Tests for superinvestors.py — 13F tracking of named managers.

Offline: the SEC calls are stubbed. What matters here is the logic that turns
filings into claims we would say on camera, because a wrong ticker or a double
counted manager is a factual error in a published video.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import superinvestors as si

# Normalised-name → ticker, shaped like SEC's company_tickers.json after parsing
INDEX = {
    "APPLE": "AAPL",
    "BANK OF AMERICA": "BAC",
    "HORTON D R": "DHI",
    "LOUISIANA PACIFIC": "LPX",
    "OCCIDENTAL PETROLEUM": "OXY",
    "NVIDIA": "NVDA",
    "ISHARES S P 500": "IVV",
}


def _h(cusip, issuer, value, shares, ticker=None):
    return {"cusip": cusip, "issuer": issuer, "value": value, "shares": shares,
            "ticker": ticker}


class TestNormalisation(unittest.TestCase):
    def test_strips_corporate_suffixes(self):
        self.assertEqual(si._normalise("APPLE INC"), "APPLE")
        self.assertEqual(si._normalise("CHUBB LIMITED"), "CHUBB")
        self.assertEqual(si._normalise("ALPHABET INC CL C"), "ALPHABET")

    def test_expands_filing_abbreviations(self):
        self.assertEqual(si._normalise("BANK OF AMER CORP"), "BANK OF AMERICA")
        self.assertEqual(si._normalise("OCCIDENTAL PETE CORP"), "OCCIDENTAL PETROLEUM")
        self.assertEqual(si._normalise("LOUISIANA PAC CORP"), "LOUISIANA PACIFIC")

    def test_strips_state_markers(self):
        self.assertEqual(si._normalise("MOODYS CORP /DE/"), "MOODYS")


class TestTickerResolution(unittest.TestCase):
    def test_exact_and_abbreviated(self):
        self.assertEqual(si.resolve_ticker("APPLE INC", INDEX), "AAPL")
        self.assertEqual(si.resolve_ticker("BANK OF AMER CORP", INDEX), "BAC")

    def test_word_order_difference(self):
        """'D R HORTON INC' in a filing vs 'HORTON D R' in SEC's own file."""
        self.assertEqual(si.resolve_ticker("D R HORTON INC", INDEX), "DHI")

    def test_unknown_issuer_returns_none_not_a_guess(self):
        self.assertIsNone(si.resolve_ticker("SOME PRIVATE HOLDING XYZ", INDEX))
        self.assertIsNone(si.resolve_ticker("", INDEX))
        self.assertIsNone(si.resolve_ticker(None, INDEX))

    def test_empty_index_is_safe(self):
        self.assertIsNone(si.resolve_ticker("APPLE INC", {}))


class TestDiff(unittest.TestCase):
    def setUp(self):
        self.prev = [_h("1", "APPLE INC", 1000, 100), _h("2", "NVIDIA CORP", 500, 50),
                     _h("3", "BANK OF AMER CORP", 300, 30)]
        self.cur = [_h("1", "APPLE INC", 2000, 200),      # added
                    _h("2", "NVIDIA CORP", 250, 25),      # reduced
                    _h("4", "LOUISIANA PAC CORP", 900, 90)]   # new; BAC exited

    def test_classifies_every_move(self):
        d = si.diff_holdings(self.cur, self.prev)
        self.assertEqual([r["cusip"] for r in d["added"]], ["1"])
        self.assertEqual([r["cusip"] for r in d["reduced"]], ["2"])
        self.assertEqual([r["cusip"] for r in d["new"]], ["4"])
        self.assertEqual([r["cusip"] for r in d["exited"]], ["3"])

    def test_percentage_change(self):
        d = si.diff_holdings(self.cur, self.prev)
        self.assertEqual(d["added"][0]["pct_change"], 100.0)
        self.assertEqual(d["reduced"][0]["pct_change"], -50.0)
        self.assertIsNone(d["new"][0]["pct_change"])      # no base to compare

    def test_unchanged_positions_are_not_reported(self):
        same = si.diff_holdings(self.prev, self.prev)
        self.assertEqual(same["added"] + same["reduced"] + same["new"] + same["exited"], [])

    def test_first_ever_filing_is_all_new(self):
        d = si.diff_holdings(self.cur, [])
        self.assertEqual(len(d["new"]), 3)
        self.assertEqual(d["exited"], [])


class TestFundProducts(unittest.TestCase):
    def test_detects_etfs_and_trusts(self):
        for name in ("ISHARES TR", "SPDR S&P 500 ETF TR", "VANGUARD INDEX FDS",
                     "INVESCO QQQ TR"):
            self.assertTrue(si.is_fund_product(name), name)

    def test_leaves_operating_companies_alone(self):
        for name in ("APPLE INC", "NVIDIA CORP", "BANK OF AMER CORP"):
            self.assertFalse(si.is_fund_product(name), name)


class TestMostBought(unittest.TestCase):
    def _changes(self, fund_key):
        data = {
            "berkshire": {"manager": "Warren Buffett", "name": "Berkshire Hathaway",
                          "new": [], "added": [_h("1", "APPLE INC", 1000, 100, "AAPL"),
                                               # same stock, second share class
                                               _h("1b", "APPLE INC", 500, 50, "AAPL")]},
            "scion": {"manager": "Michael Burry", "name": "Scion Asset Management",
                      "new": [_h("2", "NVIDIA CORP", 300, 30, "NVDA"),
                              _h("9", "ISHARES TR", 999, 99, "IVV")],
                      "added": []},
        }[fund_key]
        return {"fund": fund_key, "manager": data["manager"], "name": data["name"],
                "period": "2026-09-30", "filed": "2026-11-16", "compared_to": "2026-06-30",
                "holdings": [], "portfolio_value": 0,
                "changes": {"new": data["new"], "added": data["added"],
                            "reduced": [], "exited": []},
                "caveat": si.DISCLOSURE_CAVEAT}

    def test_one_line_per_manager_even_across_share_classes(self):
        """Regression: Berkshire filing two share classes counted Buffett twice."""
        with patch.object(si, "quarter_changes", side_effect=self._changes):
            rows = si.most_bought(["berkshire", "scion"])
        apple = next(r for r in rows if r["ticker"] == "AAPL")
        self.assertEqual(apple["fund_count"], 1)
        self.assertEqual(apple["funds"][0]["manager"], "Warren Buffett")
        self.assertEqual(apple["funds"][0]["value"], 1500)        # summed, not duplicated

    def test_etfs_are_excluded(self):
        with patch.object(si, "quarter_changes", side_effect=self._changes):
            rows = si.most_bought(["berkshire", "scion"])
        self.assertNotIn("IVV", [r["ticker"] for r in rows])

    def test_new_positions_score_above_top_ups(self):
        with patch.object(si, "quarter_changes", side_effect=self._changes):
            rows = si.most_bought(["berkshire", "scion"])
        self.assertEqual(rows[0]["ticker"], "NVDA")       # new beats added
        self.assertEqual(rows[0]["new_positions"], 1)

    def test_overlap_with_congress(self):
        with patch.object(si, "quarter_changes", side_effect=self._changes):
            hits = si.overlap_with_congress(["NVDA", "TSLA"], ["berkshire", "scion"])
        self.assertEqual([r["ticker"] for r in hits], ["NVDA"])

    def test_a_broken_fund_does_not_sink_the_rest(self):
        def flaky(key):
            if key == "berkshire":
                return {"fund": key, "error": "could not read the latest filing"}
            return self._changes("scion")
        with patch.object(si, "quarter_changes", side_effect=flaky):
            rows = si.most_bought(["berkshire", "scion"])
        self.assertEqual([r["ticker"] for r in rows], ["NVDA"])


class TestCaveat(unittest.TestCase):
    def test_states_the_45_day_lag(self):
        self.assertIn("45 days", si.DISCLOSURE_CAVEAT)
        self.assertIn("not what they are doing now", si.DISCLOSURE_CAVEAT)


if __name__ == "__main__":
    unittest.main()
