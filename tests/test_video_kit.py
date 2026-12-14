"""
Tests for video_kit.py — runs fully offline with injected loaders.

Covers:
  - amount range parsing
  - Congress aggregation: window by disclosure date, buy/sell split,
    bipartisan flag, ranking, disclosure lag
  - published wording guardrails (no BUY/SELL labels, disclaimer, 45-day note)
  - one failing data source doesn't kill the kit
  - build_kit writes texts, charts (both formats), data.json and a zip
"""

import json
import os
import re
import sys
import tempfile
import unittest
import zipfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import video_kit as vk

AS_OF = date(2026, 12, 11)


def _t(name, ticker, tx="Purchase", disc="2026-12-09", txd="2026-11-20",
       amount="$1,001 - $15,000", party="D", chamber="House"):
    return {"chamber": chamber, "name": name, "ticker": ticker, "asset_name": f"{ticker} Inc",
            "transaction_type": tx, "transaction_date": txd, "disclosure_date": disc,
            "amount": amount, "party": party}


TRADES = [
    _t("Alice A", "NVDA", party="D", amount="$15,001 - $50,000"),
    _t("Bob B", "NVDA", party="R", amount="$1,001 - $15,000"),
    _t("Cara C", "NVDA", party="R"),
    _t("Alice A", "MSFT", party="D", amount="$250,001 - $500,000"),
    _t("Dan D", "AAPL", tx="Sale (Partial)", party="R"),
    _t("Old O", "TSLA", disc="2026-11-01"),                       # outside window
    _t("Eve E", "AMZN", tx="Exchange"),                           # neither buy nor sell
]

SECTORS = {"spy_30d": 1.0, "sectors": {
    "Technology": {"etf": "XLK", "ret_5d": 2.5, "ret_30d": 4.0, "momentum": "hot"},
    "Energy": {"etf": "XLE", "ret_5d": -1.8, "ret_30d": -3.0, "momentum": "cold"},
    "Utilities": {"etf": "XLU", "ret_5d": 0.4, "ret_30d": 0.1, "momentum": "neutral"},
    "Healthcare": {"etf": "XLV", "ret_5d": -0.2, "ret_30d": 1.0, "momentum": "neutral"},
}}

SENTIMENT = {"score": 62.0, "label": "Greed", "signals": [
    {"name": "VIX (Volatility)", "score": 70, "detail": "Calm (14.2)"},
    {"name": "SPY Momentum", "score": 65, "detail": "Above 125d SMA"},
]}

MACRO = {"fed_funds_rate": 3.88, "treasury_10y": 4.12, "cpi_yoy_pct": 2.7, "rate_direction": "cutting"}


COMMITTEE_LOOKUP = {
    "by_bioguide": {
        "A001": [{"id": "HSBA", "name": "House Committee on Financial Services",
                  "short": "Financial Services", "chamber": "house", "title": "", "oversees": True}],
        "B001": [{"id": "HSAS", "name": "House Committee on Armed Services",
                  "short": "Armed Services", "chamber": "house", "title": "", "oversees": True}],
    },
    "name_to_bioguide": {"alice a": "A001", "bob b": "B001"},
    "last_name_to_bioguide": {"a": ["A001"], "b": ["B001"]},
}

PROFILES = {
    "NVDA": {"sector": "Technology", "industry": "Semiconductors", "price": 180.0, "analysts": 50},
    "MSFT": {"sector": "Technology", "industry": "Software", "price": 420.0, "analysts": 45},
    "AAPL": {"sector": "Technology", "industry": "Consumer Electronics", "price": 230.0, "analysts": 40},
}


def _loaders(**over):
    base = {"trades": lambda: TRADES, "sectors": lambda: SECTORS, "sentiment": lambda: SENTIMENT,
            "macro": lambda: MACRO, "earnings": lambda tks: {"NVDA": "2026-12-20", "MSFT": "2027-03-01"},
            "profiles_for": lambda tks: PROFILES,
            "committee_lookup": lambda: COMMITTEE_LOOKUP,
            # Stubbed: the real loader calls SEC. Tests must never hit the network.
            "smart_money": lambda tks: {}}
    base.update(over)
    return base


class TestParseAmount(unittest.TestCase):
    def test_range(self):
        self.assertEqual(vk.parse_amount("$1,001 - $15,000"), (1001, 15000))

    def test_over(self):
        self.assertEqual(vk.parse_amount("Over $50,000,000"), (50_000_000, 50_000_000))

    def test_garbage(self):
        self.assertEqual(vk.parse_amount("N/A"), (0, 0))
        self.assertEqual(vk.parse_amount(None), (0, 0))


class TestCongressSummary(unittest.TestCase):
    def setUp(self):
        self.s = vk.summarize_congress(TRADES, date(2026, 12, 5), AS_OF)

    def test_window_uses_disclosure_date(self):
        self.assertEqual(self.s["filings"], 6)
        self.assertNotIn("TSLA", [r["ticker"] for r in self.s["top_buys"]])

    def test_buy_sell_split(self):
        self.assertEqual(self.s["buy_trades"], 4)
        self.assertEqual(self.s["sell_trades"], 1)
        self.assertEqual(self.s["top_sells"][0]["ticker"], "AAPL")

    def test_ranking_and_bipartisan(self):
        top = self.s["top_buys"][0]
        self.assertEqual(top["ticker"], "NVDA")
        self.assertEqual(top["politician_count"], 3)
        self.assertTrue(top["bipartisan"])
        self.assertEqual((top["amount_low"], top["amount_high"]), (17003, 80000))
        msft = next(r for r in self.s["top_buys"] if r["ticker"] == "MSFT")
        self.assertFalse(msft["bipartisan"])

    def test_lag(self):
        self.assertEqual(self.s["median_disclosure_lag_days"], 19)

    def test_empty(self):
        s = vk.summarize_congress([], date(2026, 12, 5), AS_OF)
        self.assertEqual(s["top_buys"], [])
        self.assertIsNone(s["median_disclosure_lag_days"])


class TestNamesAndSectors(unittest.TestCase):
    def test_clean_name(self):
        self.assertEqual(vk.clean_name("John J Mr McGuire"), "John J McGuire")
        self.assertEqual(vk.clean_name("Hon. Jane Doe"), "Jane Doe")
        self.assertEqual(vk.clean_name("Mrsa Smith"), "Mrsa Smith")
        self.assertEqual(vk.clean_name(None), "Unknown")

    def test_falling_sectors_never_called_strongest(self):
        rot = {"sectors": {n: {"etf": n, "ret_5d": v} for n, v in
                           {"A": 1.4, "B": -1.8, "C": -2.2, "D": -5.4, "E": -4.8}.items()}}
        s = vk.summarize_sectors(rot)
        self.assertEqual([r["sector"] for r in s["leaders"]], ["A"])
        self.assertEqual([r["sector"] for r in s["laggards"]], ["D", "E", "C"])
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(sectors=lambda: rot))
        script = vk.build_script(d)
        self.assertIn("1 of 5 sectors rose", script)
        self.assertNotIn("Strongest", script)
        self.assertIn("rose 1.4% in five days, while D fell 5.4%", vk.build_shorts(d))

    def test_all_sectors_down(self):
        rot = {"sectors": {n: {"etf": n, "ret_5d": v} for n, v in {"A": -0.5, "B": -1.0, "C": -2.0}.items()}}
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(sectors=lambda: rot))
        self.assertIn("all 3 sectors fell", vk.build_script(d))
        self.assertNotIn("Hot and cold", vk.build_shorts(d))


class TestSentiment(unittest.TestCase):
    def test_emoji_stripped_from_label(self):
        self.assertEqual(vk.summarize_sentiment({"score": 33, "label": "\U0001F628 Fear"})["label"], "Fear")
        self.assertEqual(vk.summarize_sentiment({"score": 80, "label": "Extreme Greed"})["label"], "Extreme Greed")


class TestCollect(unittest.TestCase):
    def test_earnings_filtered_to_60_days(self):
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders())
        self.assertEqual(d["earnings_next_60d"], {"NVDA": "2026-12-20"})

    def test_failing_source_is_recorded_not_raised(self):
        def boom():
            raise RuntimeError("network down")
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(sectors=boom))
        self.assertIn("Sector rotation", d["errors"])
        self.assertEqual(d["sectors"]["all"], [])
        self.assertEqual(d["congress"]["top_buys"][0]["ticker"], "NVDA")

    def test_sector_leaders_laggards(self):
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders())
        self.assertEqual(d["sectors"]["leaders"][0]["sector"], "Technology")
        self.assertEqual(d["sectors"]["laggards"][0]["sector"], "Energy")


class TestCommitteeAttachment(unittest.TestCase):
    def _data(self, profiles=None):
        ld = _loaders() if profiles is None else _loaders(profiles_for=lambda t: profiles)
        return vk.collect_week_data(as_of=AS_OF, loaders=ld)

    def test_seats_attached_overlap_only_when_jurisdiction_matches(self):
        d = self._data()
        nvda = next(r for r in d["congress"]["top_buys"] if r["ticker"] == "NVDA")
        self.assertEqual(nvda["committees"]["Alice A"], ["Financial Services"])
        self.assertEqual(nvda["sector"], "Technology")
        self.assertEqual(nvda["overlaps"], [])          # Financial Services ≠ Technology

    def test_overlap_fires_on_matching_sector(self):
        d = self._data({"NVDA": {"sector": "Financial Services", "industry": "Banks",
                                 "price": 180.0, "analysts": 50}})
        nvda = next(r for r in d["congress"]["top_buys"] if r["ticker"] == "NVDA")
        self.assertEqual([o["name"] for o in nvda["overlaps"]], ["Alice A"])
        script, shorts, titles = vk.build_script(d), vk.build_shorts(d), vk.build_titles(d)
        self.assertIn("Committee overlaps", script)
        self.assertIn("not evidence", script)           # caveat travels with the claim
        self.assertIn("Committee overlap", shorts)
        self.assertIn("Financial Services", titles)

    def test_missing_sector_data_is_safe(self):
        d = self._data({})
        for r in d["congress"]["top_buys"]:
            self.assertEqual(r["overlaps"], [])
        self.assertNotIn("Committee overlaps", vk.build_script(d))

    def test_committee_source_failure_does_not_break_kit(self):
        def boom():
            raise RuntimeError("github down")
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(committee_lookup=boom))
        self.assertIn("Committee membership", d["errors"])
        self.assertIn("NVDA", vk.build_script(d))

    def test_no_accusation_wording(self):
        """'insider trading' may appear ONLY inside the disclaiming caveat."""
        d = self._data({"NVDA": {"sector": "Financial Services", "industry": "Banks",
                                 "price": 180.0, "analysts": 50}})
        for text in (vk.build_script(d), vk.build_shorts(d), vk.build_titles(d)):
            low = text.lower()
            for banned in ("illegal", "corrupt", "scandal", "profited from"):
                self.assertNotIn(banned, low)
            without_caveat = low.replace(vk.DISCLAIMER.lower(), "")
            from committees import OVERLAP_CAVEAT
            without_caveat = without_caveat.replace(OVERLAP_CAVEAT.lower(), "")
            self.assertNotIn("insider", without_caveat)


class TestStockPicking(unittest.TestCase):
    def test_foreign_otc_detection(self):
        for bad in ("MRAAF", "NOKBF", "SNEJF", "WUXIF", "TCEHY"):
            self.assertTrue(vk.is_foreign_otc(bad), bad)
        for good in ("AAPL", "NVDA", "F", "GOOG", "BRK", "SOFI"):
            self.assertFalse(vk.is_foreign_otc(good), good)

    def test_exclusion_reasons(self):
        self.assertEqual(vk.ticker_exclusion("MRAAF"), "foreign OTC listing")
        self.assertEqual(vk.ticker_exclusion("ABCD", {"price": 2.0}), "trades under $5")
        self.assertEqual(vk.ticker_exclusion("ABCD", {"price": 50.0, "analysts": 0}),
                         "no analyst coverage")
        self.assertIsNone(vk.ticker_exclusion("AAPL", {"price": 230.0, "analysts": 40}))
        self.assertIsNone(vk.ticker_exclusion("AAPL", {}))        # unknown = keep

    def test_junk_tickers_never_reach_the_ranking(self):
        trades = TRADES + [_t("Zed Z", "MRAAF"), _t("Zed Z", "NOKBF")]
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(trades=lambda: trades))
        tickers = [r["ticker"] for r in d["congress"]["top_buys"]]
        self.assertNotIn("MRAAF", tickers)
        self.assertEqual(d["congress"]["excluded_tickers"], ["MRAAF", "NOKBF"])
        # It may appear ONLY in the "left out on purpose" note, never as a pick,
        # and never in a title or Short.
        script = vk.build_script(d)
        for line in script.splitlines():
            if "MRAAF" in line:
                self.assertIn("Left out on purpose", line)
        self.assertNotIn("MRAAF", vk.build_titles(d))
        self.assertNotIn("MRAAF", vk.build_shorts(d))

    def test_cheap_stock_is_filtered_with_a_reason(self):
        profiles = dict(PROFILES)
        profiles["NVDA"] = {"sector": "Technology", "price": 2.5, "analysts": 10}
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(profiles_for=lambda t: profiles))
        self.assertNotIn("NVDA", [r["ticker"] for r in d["congress"]["top_buys"]])
        self.assertEqual([x["reason"] for x in d["congress"]["filtered_out"]],
                         ["trades under $5"])

    def test_committee_overlap_wins_the_focus_slot(self):
        profiles = dict(PROFILES)
        profiles["MSFT"] = {"sector": "Financial Services", "industry": "Banks",
                            "price": 420.0, "analysts": 45}
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(profiles_for=lambda t: profiles))
        # NVDA has more buyers, but MSFT has the committee overlap
        self.assertEqual(d["focus"]["ticker"], "MSFT")
        self.assertIn("committee", d["focus"]["reasons"][0])
        self.assertIn("Focus stock: MSFT", vk.build_script(d))
        self.assertIn("Why Congress Is Buying MSFT", vk.build_titles(d))

    def test_falls_back_to_most_bought_when_nothing_stands_out(self):
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders())
        self.assertEqual(d["focus"]["ticker"], "NVDA")      # 3 buyers, bipartisan

    def test_no_buys_means_no_focus(self):
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(trades=lambda: []))
        self.assertIsNone(d["focus"])
        vk.build_script(d)      # must still render


class TestSmartMoney(unittest.TestCase):
    """Congress and a named fund manager buying the same stock is the top hook."""

    SM = {"NVDA": {"ticker": "NVDA", "funds": [{"manager": "Michael Burry", "action": "new"},
                                               {"manager": "David Tepper", "action": "added"}]}}

    def test_overlap_is_attached_and_spoken(self):
        d = vk.collect_week_data(as_of=AS_OF,
                                 loaders=_loaders(smart_money=lambda t: self.SM))
        nvda = next(r for r in d["congress"]["top_buys"] if r["ticker"] == "NVDA")
        self.assertEqual([f["manager"] for f in nvda["smart_money"]],
                         ["Michael Burry", "David Tepper"])
        self.assertIn("Michael Burry", vk.build_script(d))

    def test_overlap_lifts_the_focus_stock(self):
        d = vk.collect_week_data(as_of=AS_OF,
                                 loaders=_loaders(smart_money=lambda t: self.SM))
        self.assertEqual(d["focus"]["ticker"], "NVDA")
        self.assertTrue(any("Burry" in r for r in d["focus"]["reasons"]))

    def test_no_overlap_leaves_rows_clean(self):
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders())
        for r in d["congress"]["top_buys"]:
            self.assertEqual(r["smart_money"], [])

    def test_failure_does_not_break_the_kit(self):
        def boom(t):
            raise RuntimeError("SEC down")
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(smart_money=boom))
        self.assertIn("Smart money (13F)", d["errors"])
        self.assertTrue(vk.build_script(d))


class TestWordingGuardrails(unittest.TestCase):
    def setUp(self):
        self.data = vk.collect_week_data(as_of=AS_OF, loaders=_loaders())
        self.texts = [vk.build_script(self.data), vk.build_shorts(self.data), vk.build_titles(self.data)]

    def test_no_signal_labels(self):
        for text in self.texts:
            self.assertIsNone(re.search(r"\b(STRONG BUY|BUY|SELL|AVOID)\b", text), text[:200])

    def test_disclaimer_and_delay_note(self):
        script, _, titles = self.texts
        self.assertIn(vk.DISCLAIMER, script)
        self.assertIn(vk.DISCLAIMER, titles)
        self.assertIn("45 days", script)

    def test_mentions_data(self):
        script = self.texts[0]
        for needle in ("NVDA", "both parties", "Technology", "62 out of 100", "19 days"):
            self.assertIn(needle, script)

    def test_empty_week_still_renders(self):
        d = vk.collect_week_data(as_of=AS_OF, loaders=_loaders(trades=lambda: [], sectors=lambda: {},
                                                               sentiment=lambda: {}, macro=lambda: {}))
        self.assertIn("quiet", vk.build_script(d))
        vk.build_shorts(d)
        vk.build_titles(d)


class TestBuildKit(unittest.TestCase):
    def test_writes_everything(self):
        data = vk.collect_week_data(as_of=AS_OF, loaders=_loaders())
        with tempfile.TemporaryDirectory() as tmp:
            kit = vk.build_kit(data, out_root=tmp)
            for name in ("script.md", "shorts.md", "titles.md", "data.json"):
                self.assertTrue(os.path.isfile(os.path.join(kit["dir"], name)), name)
            self.assertEqual(len(kit["charts"]["16x9"]), 3)
            self.assertEqual(len(kit["charts"]["9x16"]), 3)
            from PIL import Image
            self.assertEqual(Image.open(kit["charts"]["16x9"][0]).size, (1920, 1080))
            self.assertEqual(Image.open(kit["charts"]["9x16"][0]).size, (1080, 1920))
            with zipfile.ZipFile(kit["zip"]) as z:
                names = z.namelist()
            self.assertIn("2026-12-11/script.md", names)
            self.assertIn("2026-12-11/charts/9x16/02_sectors.png", names)
            with open(os.path.join(kit["dir"], "data.json")) as f:
                self.assertEqual(json.load(f)["as_of"], "2026-12-11")
            self.assertNotIn("errors", {k for k, v in data.items() if v and k == "errors"})

    def test_rebuild_overwrites(self):
        data = vk.collect_week_data(as_of=AS_OF, loaders=_loaders())
        with tempfile.TemporaryDirectory() as tmp:
            vk.build_kit(data, out_root=tmp)
            kit = vk.build_kit(data, out_root=tmp)
            self.assertTrue(os.path.isfile(kit["zip"]))


if __name__ == "__main__":
    unittest.main()
