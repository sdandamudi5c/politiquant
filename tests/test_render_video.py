"""
Tests for render_video.py — the narration that actually gets spoken aloud.

The script in a kit is written for a human to read and edit, so it contains
stage directions ("Say on screen:", "[$___]") and markdown. Narration is built
separately from the data; these tests make sure that separation holds and that
the published-wording rules survive into the audio.

Pure functions only: no `say`, no ffmpeg, so this runs anywhere in milliseconds.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import render_video as rv
import video_kit as vk
from committees import OVERLAP_CAVEAT


def _row(ticker="NVDA", n=3, bipartisan=True, overlaps=None, **kw):
    row = {
        "ticker": ticker, "asset_name": f"{ticker} Inc", "politician_count": n,
        "politicians": [f"Pol {i}" for i in range(n)], "parties": ["D", "R"] if bipartisan else ["R"],
        "bipartisan": bipartisan, "trade_count": n, "amount_low": 17003, "amount_high": 80000,
        "details": [], "committees": {"Pol 0": ["Armed Services"]}, "overlaps": overlaps or [],
        "sector": "Technology", "industry": "Semiconductors",
    }
    row.update(kw)
    return row


def _data(**over):
    data = {
        "as_of": "2026-12-12",
        "focus": {"ticker": "NVDA", "score": 55.0, "reasons": ["3 politicians bought it"]},
        "congress": {
            "window_start": "2026-12-06", "window_end": "2026-12-12",
            "filings": 44, "buy_trades": 26, "sell_trades": 8, "unique_politicians": 8,
            "median_disclosure_lag_days": 27,
            "top_buys": [_row(), _row("MSFT", 2, False), _row("SPGI", 1, False)],
            "top_sells": [], "excluded_tickers": [], "filtered_out": [],
        },
        "sectors": {"all": [{"sector": "Technology", "ret_5d": 1.4},
                            {"sector": "Energy", "ret_5d": -5.9}],
                    "leaders": [{"sector": "Technology", "ret_5d": 1.4}],
                    "laggards": [{"sector": "Energy", "ret_5d": -5.9}],
                    "up_count": 1, "down_count": 1},
        "sentiment": {"score": 33.0, "label": "Fear", "signals": []},
        "macro": {},
        "earnings_next_60d": {"JPM": "2027-01-14", "MSFT": "2027-01-27"},
    }
    data.update(over)
    return data


class TestNarrationSafety(unittest.TestCase):
    def setUp(self):
        self.segs = rv.build_narration(_data())
        self.spoken = " ".join(s["text"] for s in self.segs)

    def test_no_stage_directions_or_placeholders(self):
        """The script's creator notes must never reach the voice track."""
        for bad in ("[", "]", "_", "**", "Say on screen", "Talking point", "Check:"):
            self.assertNotIn(bad, self.spoken, f"{bad!r} leaked into narration")

    def test_no_signal_labels_or_predictions(self):
        for bad in ("STRONG BUY", "AVOID", "ML:", "predicted return"):
            self.assertNotIn(bad, self.spoken)

    def test_disclaimer_is_spoken(self):
        self.assertIn(vk.DISCLAIMER, self.spoken)

    def test_45_day_delay_is_spoken(self):
        self.assertIn("45 days", self.spoken)
        self.assertIn("27 days", self.spoken)      # this week's measured gap

    def test_overlap_never_spoken_without_its_caveat(self):
        overlaps = [{"name": "Pol 0", "committees": ["Financial Services"],
                     "matched_on": "sector",
                     "sentence": "Pol 0 sits on the Financial Services committee, "
                                 "whose policy area covers JPM's sector."}]
        d = _data()
        d["congress"]["top_buys"] = [_row("JPM", 2, False, overlaps=overlaps)]
        spoken = " ".join(s["text"] for s in rv.build_narration(d))
        self.assertIn("Financial Services committee", spoken)
        self.assertIn(OVERLAP_CAVEAT, spoken)

    def test_every_segment_has_text_and_a_slide(self):
        for seg in self.segs:
            self.assertTrue(seg["text"].strip())
            self.assertIn("type", seg["slide"])


class TestSpeechFormatting(unittest.TestCase):
    def test_tickers_are_spelled_out_for_the_voice(self):
        self.assertEqual(rv._say_ticker("AMZN"), "A M Z N")

    def test_captions_restore_the_plain_ticker(self):
        spoken = "members bought A M Z N and M S F T today"
        self.assertEqual(rv.caption_text(spoken, ["AMZN", "MSFT"]),
                         "members bought AMZN and MSFT today")

    def test_money_is_spoken_not_abbreviated(self):
        self.assertEqual(rv._spoken_money(17003), "17 thousand dollars")
        self.assertEqual(rv._spoken_money(2_500_000), "2.5 million dollars")
        self.assertEqual(rv._spoken_money(500), "500 dollars")

    def test_wrap_keeps_deliberate_line_breaks(self):
        """Regression: the earnings list was re-flowed into one run-on line."""
        out = rv._wrap("JPM — Jan 14\nMSFT — Jan 27", 40)
        self.assertEqual(out.split("\n"), ["JPM — Jan 14", "MSFT — Jan 27"])

    def test_wrap_still_wraps_long_lines(self):
        self.assertEqual(len(rv._wrap("word " * 40, 30).split("\n")), 7)


class TestLayout(unittest.TestCase):
    """Regressions from frames that were actually inspected."""

    def test_long_title_shrinks_to_fit(self):
        txt, size = rv._fit("Who Oversees What They Bought", 22, 86)
        self.assertIn("\n", txt)                       # wrapped
        for line in txt.split("\n"):
            self.assertLessEqual(len(line), 22)
        self.assertLessEqual(size, 86)

    def test_short_title_keeps_full_size(self):
        txt, size = rv._fit("Earnings ahead", 22, 86)
        self.assertNotIn("\n", txt)
        self.assertEqual(size, 86)

    def test_font_never_collapses(self):
        _, size = rv._fit("x" * 300, 22, 86)
        self.assertGreaterEqual(size, int(86 * 0.55))

    def test_reveal_frames_cover_the_whole_segment(self):
        spec = {"type": "text", "heading": "H", "body": "B", "footer": "F"}
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            frames = rv.render_segment_frames(spec, _data(), tmp, 0, 6.0, tmp)
            total = sum(d for _, d in frames)
            self.assertAlmostEqual(total, 6.0, places=1)
            self.assertGreater(len(frames), 2)          # actually animates

    def test_very_short_segment_still_renders(self):
        spec = {"type": "text", "heading": "H", "body": "", "footer": ""}
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            frames = rv.render_segment_frames(spec, _data(), tmp, 0, 0.3, tmp)
            self.assertTrue(frames)
            self.assertGreater(sum(d for _, d in frames), 0)

    def test_long_lines_are_clipped_not_overflowed(self):
        """Regression: a long committee list ran off the right edge."""
        long = "John J McGuire: Armed Services, Oversight and Government Reform"
        out = rv._clip(long, 56)
        self.assertLessEqual(len(out), 56)
        self.assertTrue(out.endswith("…"))
        self.assertEqual(rv._clip("short", 56), "short")      # untouched

    def test_stock_slide_caps_its_lines(self):
        """Regression: extra lines collided with the footer disclaimer."""
        spec = {"type": "stock", "ticker": "AMZN", "name": "Amazon",
                "lines": [f"line {i}" for i in range(12)]}
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = rv.render_slide(spec, os.path.join(tmp, "s.png"), tmp)
            self.assertTrue(os.path.getsize(path) > 0)

    def test_ease_is_monotonic_and_bounded(self):
        vals = [rv._ease(i / 10) for i in range(11)]
        self.assertEqual(vals, sorted(vals))
        self.assertAlmostEqual(vals[0], 0.0, places=2)
        self.assertAlmostEqual(vals[-1], 1.0, places=2)


class TestSmartMoneyNarration(unittest.TestCase):
    def test_managers_are_named_in_the_stock_segment(self):
        d = _data()
        d["congress"]["top_buys"][0]["smart_money"] = [
            {"manager": "Michael Burry", "action": "new"},
            {"manager": "David Tepper", "action": "added"}]
        segs = rv.build_narration(d)
        stock = next(s for s in segs if s["slide"]["type"] == "stock")
        self.assertIn("Michael Burry", stock["text"])
        self.assertIn("not just Congress", stock["text"])
        self.assertTrue(any("Also bought by" in l for l in stock["slide"]["lines"]))

    def test_absent_smart_money_adds_nothing(self):
        segs = rv.build_narration(_data())
        stock = next(s for s in segs if s["slide"]["type"] == "stock")
        self.assertNotIn("not just Congress", stock["text"])


class TestCommitteeLead(unittest.TestCase):
    def test_overlap_week_opens_with_the_committee(self):
        overlaps = [{"name": "Pol 0", "committees": ["Financial Services"],
                     "matched_on": "sector",
                     "sentence": "Pol 0 sits on the Financial Services committee, "
                                 "whose policy area covers JPM's sector."}]
        d = _data()
        d["congress"]["top_buys"] = [_row("JPM", 2, False, overlaps=overlaps)]
        segs = rv.build_narration(d)
        self.assertIn("Financial Services committee", segs[0]["text"])
        self.assertIn("Financial Services", segs[0]["slide"]["title"])

    def test_quiet_week_still_opens_on_the_committee_question(self):
        segs = rv.build_narration(_data())        # no overlaps in the fixture
        self.assertIn("committee that regulates it", segs[0]["text"])
        self.assertIn("Oversees", segs[0]["slide"]["title"])

    def test_stock_segments_name_committees_before_money(self):
        segs = rv.build_narration(_data())
        stock = next(s for s in segs if s["slide"]["type"] == "stock")
        self.assertLess(stock["text"].index("sits on"), stock["text"].index("worth between"))


class TestNarrationShape(unittest.TestCase):
    def test_quiet_week_still_produces_a_video(self):
        d = _data()
        d["congress"]["top_buys"] = []
        d["focus"] = None
        segs = rv.build_narration(d)
        self.assertGreaterEqual(len(segs), 3)
        self.assertIn("quiet", segs[0]["text"].lower())

    def test_missing_sections_are_skipped_not_faked(self):
        d = _data(sectors={"all": [], "leaders": [], "laggards": [],
                           "up_count": 0, "down_count": 0},
                  sentiment={}, earnings_next_60d={})
        spoken = " ".join(s["text"] for s in rv.build_narration(d))
        self.assertNotIn("sectors rose", spoken)
        self.assertNotIn("mood gauge", spoken)
        self.assertIn(vk.DISCLAIMER, spoken)

    def test_hook_leads_with_the_focus_stock(self):
        segs = rv.build_narration(_data())
        self.assertIn("N V D A", segs[0]["text"])


if __name__ == "__main__":
    unittest.main()
