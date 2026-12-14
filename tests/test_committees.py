"""
Tests for committees.py — offline, with a stubbed lookup.

Covers:
  - name matching: exact, honorifics/suffixes, middle names, unique last name
  - ambiguous last names are NOT guessed
  - long committee names shorten
  - overlap only fires on real sector/industry jurisdiction
  - the published sentence stays factual (no accusation wording)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import committees as C

LOOKUP = {
    "by_bioguide": {
        "M001": [{"id": "HSAS", "name": "House Committee on Armed Services", "short": "Armed Services",
                  "chamber": "house", "title": "", "oversees": True},
                 {"id": "HSGO", "name": "House Committee on Oversight and Government Reform",
                  "short": "Oversight and Government Reform", "chamber": "house", "title": "", "oversees": False}],
        "S001": [{"id": "HSBA", "name": "House Committee on Financial Services", "short": "Financial Services",
                  "chamber": "house", "title": "Chairman", "oversees": True}],
        "T001": [{"id": "SSAF", "name": "Senate Committee on Agriculture", "short": "Agriculture",
                  "chamber": "senate", "title": "", "oversees": True}],
        "A001": [], "A002": [],
    },
    "name_to_bioguide": {
        "john mcguire": "M001", "john j mcguire": "M001",
        "maria salazar": "S001", "maria elvira salazar": "S001",
        "tommy tuberville": "T001",
        "alex smith": "A001", "alice smith": "A002",
    },
    "last_name_to_bioguide": {
        "mcguire": ["M001"], "salazar": ["S001"], "tuberville": ["T001"],
        "smith": ["A001", "A002"],
    },
}


class TestNameMatching(unittest.TestCase):
    def test_exact(self):
        self.assertEqual(C.committee_labels("Maria Elvira Salazar", LOOKUP), ["Financial Services"])

    def test_honorific_in_middle(self):
        self.assertEqual(C.committee_labels("John J Mr McGuire", LOOKUP),
                         ["Armed Services", "Oversight and Government Reform"])

    def test_unique_last_name_fallback(self):
        # 'Thomas H Tuberville' (PTR) vs 'Tommy Tuberville' (official)
        self.assertEqual(C.committee_labels("Thomas H Tuberville", LOOKUP), ["Agriculture"])

    def test_ambiguous_last_name_is_not_guessed(self):
        self.assertEqual(C.get_committees("Zachary Smith", LOOKUP), [])

    def test_unknown_and_empty(self):
        self.assertEqual(C.get_committees("Nobody Here", LOOKUP), [])
        self.assertEqual(C.get_committees("", LOOKUP), [])
        self.assertEqual(C.get_committees(None, LOOKUP), [])

    def test_only_oversight_filter(self):
        self.assertEqual(C.committee_labels("John J Mr McGuire", LOOKUP, only_oversight=True),
                         ["Armed Services"])


class TestShortName(unittest.TestCase):
    def test_strips_prefixes(self):
        cases = {
            "House Committee on the Judiciary": "Judiciary",
            "Senate Committee on Veterans' Affairs": "Veterans' Affairs",
            "House Permanent Select Committee on Intelligence": "Intelligence",
            "Senate Special Committee on Aging": "Aging",
        }
        for full, short in cases.items():
            self.assertEqual(C._short_name(full), short)


class TestOverlap(unittest.TestCase):
    def test_sector_match(self):
        hits = C.find_overlap("Maria Elvira Salazar", "Financial Services", lookup=LOOKUP)
        self.assertEqual([h["short"] for h in hits], ["Financial Services"])
        self.assertEqual(hits[0]["matched_on"], "sector")

    def test_industry_match(self):
        hits = C.find_overlap("John J Mr McGuire", "Industrials", "Aerospace & Defense", lookup=LOOKUP)
        self.assertTrue(hits and hits[0]["matched_on"] == "sector")
        hits2 = C.find_overlap("John J Mr McGuire", "Technology", "Aerospace & Defense", lookup=LOOKUP)
        self.assertEqual(hits2[0]["matched_on"], "industry")

    def test_no_overlap(self):
        self.assertEqual(C.find_overlap("Maria Elvira Salazar", "Technology", lookup=LOOKUP), [])
        self.assertEqual(C.find_overlap("Maria Elvira Salazar", None, None, lookup=LOOKUP), [])

    def test_non_oversight_committee_never_matches(self):
        # HSGO has no sector jurisdiction configured
        hits = C.find_overlap("John J Mr McGuire", "Financial Services", lookup=LOOKUP)
        self.assertEqual(hits, [])


class TestSentence(unittest.TestCase):
    def test_wording_is_factual(self):
        hits = C.find_overlap("Maria Elvira Salazar", "Financial Services", lookup=LOOKUP)
        sent = C.overlap_sentence("Maria Elvira Salazar", "JPM", hits)
        self.assertIn("Financial Services", sent)
        self.assertIn("(Chairman)", sent)
        for banned in ("insider", "illegal", "corrupt", "scandal", "profited"):
            self.assertNotIn(banned, sent.lower())

    def test_empty(self):
        self.assertEqual(C.overlap_sentence("X", "Y", []), "")

    def test_caveat_disclaims(self):
        self.assertIn("not evidence", C.OVERLAP_CAVEAT.lower())


if __name__ == "__main__":
    unittest.main()
