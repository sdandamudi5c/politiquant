"""
Tests for study_kit.py and the study narration in render_video.py.

The whole point of this video is that the finding is negative, so these tests
guard against the numbers being quietly dressed up: the caveats must be spoken,
every tracked manager must appear (no cherry-picking the winners), and the
headline must not be softened when the result is bad.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import render_video as rv
import study_kit as sk
import video_kit as vk


def _results(med30=-0.26, med90=-1.75, win90=45.4):
    return {
        "disclosures": 4413, "measured": 3786,
        "window": ["2022-05-06", "2026-12-13"],
        "caveat": "13F filings are due 45 days after the quarter ends.",
        "summary": {"n_disclosures": 3786, "horizons": {
            "30": {"raw": {"n": 3786, "median": -0.22, "mean": 0.24, "win_rate": 48.7,
                           "best": 10.0, "worst": -9.0},
                   "excess": {"n": 3786, "median": med30, "mean": 0.64, "win_rate": 49.0,
                              "best": 9.0, "worst": -8.0},
                   "by_action": {"new": {"n": 1558, "median": 0.14, "mean": 0.96,
                                         "win_rate": 50.6, "best": 1, "worst": -1},
                                 "added": {"n": 2228, "median": -0.52, "mean": 0.42,
                                           "win_rate": 48.0, "best": 1, "worst": -1}},
                   "by_manager": {}},
            "90": {"raw": {"n": 3786, "median": 1.65, "mean": 3.61, "win_rate": 54.1,
                           "best": 50.0, "worst": -40.0},
                   "excess": {"n": 3786, "median": med90, "mean": -0.39,
                              "win_rate": win90, "best": 44.0, "worst": -45.0},
                   "by_action": {"new": {"n": 1558, "median": -0.78, "mean": 0.79,
                                         "win_rate": 48.3, "best": 1, "worst": -1},
                                 "added": {"n": 2228, "median": -2.36, "mean": -1.22,
                                           "win_rate": 43.4, "best": 1, "worst": -1}},
                   "by_manager": {
                       "David Einhorn": {"n": 73, "median": 3.08, "mean": 2.73,
                                         "win_rate": 52.1, "best": 1, "worst": -1},
                       "Warren Buffett": {"n": 51, "median": -3.48, "mean": -3.76,
                                          "win_rate": 33.3, "best": 1, "worst": -1},
                       "Chase Coleman": {"n": 107, "median": -7.28, "mean": -5.48,
                                         "win_rate": 39.3, "best": 1, "worst": -1},
                       "Nobody": {"n": 0}}}}},
    }


class TestBuildData(unittest.TestCase):
    def setUp(self):
        self.data = sk.build_data(_results())

    def test_marks_itself_as_a_study(self):
        self.assertEqual(self.data["kind"], "study")

    def test_managers_ranked_best_to_worst(self):
        names = [r["manager"] for r in self.data["by_manager"]]
        self.assertEqual(names, ["David Einhorn", "Warren Buffett", "Chase Coleman"])

    def test_managers_without_data_are_dropped(self):
        self.assertNotIn("Nobody", [r["manager"] for r in self.data["by_manager"]])

    def test_splits_winners_from_losers(self):
        self.assertEqual([r["manager"] for r in self.data["beat"]], ["David Einhorn"])
        self.assertEqual([r["manager"] for r in self.data["lagged"]],
                         ["Warren Buffett", "Chase Coleman"])


class TestScriptHonesty(unittest.TestCase):
    def setUp(self):
        self.data = sk.build_data(_results())
        self.script = sk.build_script(self.data)

    def test_every_manager_appears_no_cherry_picking(self):
        for name in ("David Einhorn", "Warren Buffett", "Chase Coleman"):
            self.assertIn(name, self.script)

    def test_sample_sizes_are_shown(self):
        self.assertIn("n=51", self.script)

    def test_limitations_section_exists(self):
        self.assertIn("What this does not prove", self.script)
        self.assertIn("Survivorship", self.script)
        self.assertIn(vk.DISCLAIMER, self.script)

    def test_negative_result_is_stated_plainly(self):
        self.assertIn("-1.75%", self.script)
        self.assertIn("did not beat", sk.HEADLINE)


class TestStudyNarration(unittest.TestCase):
    def setUp(self):
        self.data = sk.build_data(_results())
        self.segs = rv.build_narration(self.data)      # dispatches on kind
        self.spoken = " ".join(s["text"] for s in self.segs)

    def test_dispatches_to_the_study_script(self):
        self.assertIn("3,786", self.segs[0]["text"])
        self.assertNotIn("Congress bought", self.spoken)

    def test_caveats_are_spoken_not_just_printed(self):
        self.assertIn("45 days", self.spoken)
        self.assertIn("famous", self.spoken)
        self.assertIn(vk.DISCLAIMER, self.spoken)

    def test_warns_about_small_samples(self):
        self.assertIn("sample sizes", self.spoken)

    def test_no_stage_directions_or_markdown(self):
        for bad in ("[", "]", "**", "_", "Say on screen"):
            self.assertNotIn(bad, self.spoken)

    def test_every_segment_has_a_slide(self):
        for seg in self.segs:
            self.assertTrue(seg["text"].strip())
            self.assertIn("type", seg["slide"])

    def test_positive_result_would_be_reported_as_positive(self):
        """The wording must follow the data, not assume the answer."""
        data = sk.build_data(_results(med30=1.2, med90=3.4, win90=61.0))
        spoken = " ".join(s["text"] for s in rv.build_narration(data))
        self.assertIn("ahead", spoken)


class TestKitFiles(unittest.TestCase):
    def test_writes_charts_script_and_zip(self):
        data = sk.build_data(_results())
        with tempfile.TemporaryDirectory() as tmp:
            kit = sk.build_kit(data, out_root=tmp)
            for name in ("script.md", "titles.md", "data.json"):
                self.assertTrue(os.path.isfile(os.path.join(kit["dir"], name)), name)
            self.assertEqual(len(kit["charts"]["16x9"]), 4)
            self.assertEqual(len(kit["charts"]["9x16"]), 4)
            self.assertTrue(os.path.isfile(kit["zip"]))
            with open(os.path.join(kit["dir"], "data.json")) as f:
                self.assertEqual(json.load(f)["kind"], "study")


if __name__ == "__main__":
    unittest.main()
