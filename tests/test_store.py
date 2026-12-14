"""
Tests for store.py (SQLite durable storage).

Regression tests for the bugs this migration fixes:
  - BUG: scraper used a RELATIVE path, so the trades you read depended on the
    folder the process was launched from.
  - BUG: every save rewrote the whole JSON file (~7 MB per full-market scan).
  - BUG: two writers (app + cron scan) clobbered each other, last writer wins.
  - BUG: a crash mid-write could truncate score_history.json entirely.

Each test runs against a temp database file, never the real one.
"""

import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import store


def _trade(doc_id="D1", ticker="AAPL", tx="Purchase", date="2026-12-01",
           disc="2026-12-05", amount="$1,001 - $15,000", name="Alice A"):
    return {"doc_id": doc_id, "chamber": "House", "name": name, "state": "CA01",
            "ticker": ticker, "asset_name": f"{ticker} Inc", "transaction_type": tx,
            "transaction_date": date, "disclosure_date": disc, "amount": amount}


def _record(rid="r1", ticker="AAPL", scored="2026-11-01", price=100.0, score=60.0):
    return {"id": rid, "scored_date": scored, "ticker": ticker, "price_at_score": price,
            "total_score": score, "factor_pts": {"rsi": 1.5, "momentum": -2.0},
            "outcome_date": None, "price_at_outcome": None, "actual_return_pct": None}


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        store._reset_for_tests(os.path.join(self._tmp.name, "test.db"))

    def tearDown(self):
        try:
            if getattr(store._local, "conn", None):
                store._local.conn.close()
        except Exception:
            pass
        self._tmp.cleanup()


class TestPaths(StoreTestCase):
    def test_db_path_is_absolute(self):
        self.assertTrue(os.path.isabs(store.DB_FILE))

    def test_scraper_paths_are_absolute(self):
        import scraper
        self.assertTrue(os.path.isabs(scraper.CACHE_FILE))
        self.assertTrue(os.path.isabs(scraper.INDEX_CACHE_FILE))

    def test_history_is_separate_from_cache_db(self):
        """Clearing cache.db must never delete ML training data."""
        import cache_db
        self.assertNotEqual(os.path.basename(cache_db._DB_FILE),
                            os.path.basename("politiquant.db"))


class TestTrades(StoreTestCase):
    def test_roundtrip_preserves_fields(self):
        t = _trade()
        store.upsert_trades([t])
        got = store.load_trades()
        self.assertEqual(len(got), 1)
        for k, v in t.items():
            self.assertEqual(got[0][k], v)

    def test_duplicate_rows_in_one_filing_are_kept(self):
        # A member really can file two identical-looking purchases in one day.
        store.upsert_trades([_trade(), _trade()])
        self.assertEqual(store.count_trades(), 2)

    def test_upsert_replaces_only_that_filing(self):
        store.upsert_trades([_trade("D1", "AAPL"), _trade("D2", "MSFT")])
        store.upsert_trades([_trade("D1", "NVDA")])          # re-parse of D1 only
        tickers = sorted(t["ticker"] for t in store.load_trades())
        self.assertEqual(tickers, ["MSFT", "NVDA"])          # D2 untouched, D1 replaced

    def test_replace_all(self):
        store.upsert_trades([_trade("D1"), _trade("D2")])
        store.replace_all_trades([_trade("D9", "TSLA")])
        self.assertEqual([t["ticker"] for t in store.load_trades()], ["TSLA"])

    def test_empty_upsert_is_noop(self):
        store.upsert_trades([_trade()])
        store.upsert_trades([])
        self.assertEqual(store.count_trades(), 1)

    def test_fetched_at_set_on_write(self):
        self.assertIsNone(store.trades_fetched_at())
        store.upsert_trades([_trade()])
        self.assertIsNotNone(store.trades_fetched_at())


class TestScoreRecords(StoreTestCase):
    def test_insert_and_read_back(self):
        store.insert_records([_record()])
        got = store.load_records()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["factor_pts"], {"rsi": 1.5, "momentum": -2.0})
        self.assertIsNone(got[0]["actual_return_pct"])

    def test_same_ticker_same_day_is_skipped(self):
        store.insert_records([_record("r1")])
        added = store.insert_records([_record("r2")])      # same ticker + date
        self.assertEqual(added, 0)
        self.assertEqual(store.count_records(), 1)

    def test_same_ticker_other_day_is_kept(self):
        store.insert_records([_record("r1", scored="2026-11-01")])
        store.insert_records([_record("r2", scored="2026-11-02")])
        self.assertEqual(store.count_records(), 2)

    def test_tickers_scored_on(self):
        store.insert_records([_record("r1", "AAPL"), _record("r2", "MSFT")])
        self.assertEqual(store.tickers_scored_on("2026-11-01"), {"AAPL", "MSFT"})
        self.assertEqual(store.tickers_scored_on("2026-11-09"), set())

    def test_pending_and_update_outcome(self):
        store.insert_records([_record("r1", scored="2026-11-01"),
                              _record("r2", "MSFT", scored="2026-12-30")])
        pending = store.pending_outcomes("2026-11-15")
        self.assertEqual([r["id"] for r in pending], ["r1"])     # r2 is too recent
        store.update_outcome("r1", "2026-12-01", 110.0, 10.0)
        self.assertEqual(store.pending_outcomes("2026-11-15"), [])
        done = store.completed_records()
        self.assertEqual(done[0]["actual_return_pct"], 10.0)
        self.assertEqual(store.count_records(completed_only=True), 1)

    def test_backfilled_flag_persists(self):
        """Backfilled rows must stay distinguishable: they carry lookahead bias."""
        store.insert_records([_record("r1", "AAPL"),
                              dict(_record("r2", "MSFT"), backfilled=True)])
        rows = {r["ticker"]: r for r in store.load_records()}
        self.assertFalse(rows["AAPL"]["backfilled"])
        self.assertTrue(rows["MSFT"]["backfilled"])
        self.assertEqual(store.count_records(backfilled_only=True), 1)
        self.assertEqual(store.count_records(), 2)

    def test_model_roundtrip(self):
        self.assertIsNone(store.get_model())
        store.set_model({"engine": "random_forest", "n_training": 42})
        self.assertEqual(store.get_model()["n_training"], 42)


class TestConcurrency(StoreTestCase):
    def test_parallel_writers_all_land(self):
        """JSON lost writes here (last writer wins); SQLite must keep all 100."""
        errors = []

        def writer(i):
            try:
                store.upsert_trades([_trade(doc_id=f"D{i}", ticker=f"T{i}")])
            except Exception as e:                      # pragma: no cover
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(100)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(store.count_trades(), 100)


class TestMigration(StoreTestCase):
    def _write(self, name, blob):
        path = os.path.join(self._tmp.name, name)
        with open(path, "w") as f:
            json.dump(blob, f)
        return path

    def test_imports_both_files_and_backs_them_up(self):
        tj = self._write("cached_trades.json",
                         {"fetched_at": "2026-12-01T00:00:00", "trades": [_trade(), _trade("D2")]})
        hj = self._write("score_history.json",
                         {"records": [_record()], "model": {"engine": "ridge", "n_training": 30}})
        done = store.migrate_json(tj, hj)
        self.assertEqual(done["trades"], 2)
        self.assertEqual(done["records"], 1)
        self.assertTrue(done["model"])
        self.assertEqual(store.count_trades(), 2)
        self.assertEqual(store.get_model()["engine"], "ridge")
        self.assertEqual(store.trades_fetched_at(), "2026-12-01T00:00:00")
        self.assertFalse(os.path.exists(tj))                 # renamed, never deleted
        self.assertTrue(os.path.exists(tj + ".migrated.bak"))
        self.assertTrue(os.path.exists(hj + ".migrated.bak"))

    def test_is_idempotent_and_never_overwrites_live_data(self):
        tj = self._write("cached_trades.json", {"trades": [_trade("OLD")]})
        store.upsert_trades([_trade("NEW")])                 # DB already has data
        done = store.migrate_json(tj, os.path.join(self._tmp.name, "missing.json"))
        self.assertEqual(done["trades"], 0)                  # skipped, table not empty
        self.assertEqual([t["doc_id"] for t in store.load_trades()], ["NEW"])

    def test_missing_files_are_fine(self):
        done = store.migrate_json(os.path.join(self._tmp.name, "nope.json"),
                                  os.path.join(self._tmp.name, "nope2.json"))
        self.assertEqual(done, {"trades": 0, "records": 0, "model": False})

    def test_corrupt_file_is_reported_not_raised(self):
        path = os.path.join(self._tmp.name, "cached_trades.json")
        with open(path, "w") as f:
            f.write("{not json")
        done = store.migrate_json(path, os.path.join(self._tmp.name, "nope.json"))
        self.assertIn("trades_error", done)
        self.assertTrue(os.path.exists(path))                # left alone for inspection


if __name__ == "__main__":
    unittest.main()
