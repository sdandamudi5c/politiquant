# PolitiQuant — Project Context for Claude Code

## What this project is
A **Streamlit stock analysis app** that scores stocks based on politician trading disclosures, fundamentals, analyst consensus, insider activity, and momentum.
Runs locally on macOS. All data sources are **free** — no paid APIs allowed.

## Critical constraint: FREE ONLY
Every data source used must be completely free:
- ✅ yfinance (free, no key)
- ✅ Finnhub free tier (`api_keys.json` → `finnhub_api_key`) — 55 calls/min hard cap
- ✅ FRED API (`api_keys.json` → `fred_api_key`) — macro indicators
- ✅ SEC EDGAR (free public API)
- ✅ Reddit public API (no key, unauthenticated)
- ❌ Polygon.io — key present in `polygon_client.py` but NOT used (paid)
- ❌ Finnhub `/stock/price-target` — returns 403 on free tier, do NOT call it

## Git safety rules — READ BEFORE EVERY COMMIT
- The repo root is now the project folder itself (`~/politiquant`), NOT the home
  directory. The old warning about `~/` being the repo root no longer applies —
  the project moved out of `~/Documents` so the launchd job could reach it.
- Still add files by explicit path rather than `git add -A`, so generated output
  (`video_kits/`, `*.db`, `ml_model.pkl`, `study_13f_results.json`, `.state/`)
  cannot slip in if `.gitignore` is ever wrong.
- Files that must **never** be committed:
  - `api_keys.json` — Finnhub + FRED API keys
  - `email_config.json` — Gmail sender credentials
  - `portfolio.json` — personal holdings
  - `cache.db`, `*.json` cache files
  - `.job_*.json` job state files

## App structure
```
app.py                      ← Streamlit main entry (Home page)
pages/
  1_Fundamental_Analysis.py ← Single-stock deep-dive
  2_Growth_Report.py        ← Market scanner (bulk scoring)
  3_Model_Performance.py    ← ML prediction history
  4_My_Portfolio.py         ← Personal portfolio tracker
  5_Politicians.py          ← Congressional trade browser
  6_Watchlist.py            ← Pinned stocks — score on demand in ~30s
  7_Trump_Portfolio.py      ← Trump family holdings + news mentions
  8_Video_Kit.py            ← Weekly YouTube kit (script, Shorts, titles, charts) via video_kit.py
watchlist.json              ← Persisted watchlist tickers (gitignored)
video_kits/                 ← Generated YouTube kits (gitignored)
```

## Key source files
| File | Purpose |
|------|---------|
| `fundamentals.py` | Core data fetcher — yfinance + Finnhub enrichment. `CACHE_VERSION=10` |
| `finnhub_client.py` | Finnhub API wrapper with 55/min sliding-window rate limiter |
| `scorer.py` | 0–100 scoring model across 10 factors |
| `score_history.py` | SQLite score history + ML return prediction |
| `job_state.py` | Persistent background job state (`.job_*.json` files) |
| `sidebar_jobs.py` | Live job progress panel rendered on every page |
| `cache_db.py` | SQLite WAL-mode cache (replaces all the old JSON caches) |
| `scraper.py` | Loads `cached_trades.json` (congressional trade data) |
| `daily_job.py` | Headless daily scorer — run via cron or manually |
| `macro_data.py` | FRED macro indicators (yield curve, CPI, fed funds) |
| `committees.py` | Committee membership + trade/sector overlap (congress-legislators, 7d cache) |
| `video_kit.py` | Weekly YouTube kit builder — script, Shorts, titles, charts, data.json |

## Architecture — fetch_fundamentals() flow
1. Check SQLite cache (24h TTL, `CACHE_VERSION=10` — bump version when adding new fields)
2. `yf.Ticker(ticker)` → fetch `t.info` (single object, REUSED for all calls)
3. Parallel yfinance fetches via `ThreadPoolExecutor(max_workers=3)`:
   - `t.history`, `t.income_stmt`, `t.cashflow`, `t.balance_sheet`
   - `t.upgrades_downgrades`, `t.news`, `t.earnings_history`
   - `fetch_institutional_data`, `fetch_insider_trades` (both cached separately)
4. Parallel Finnhub enrichment via `ThreadPoolExecutor(max_workers=4)`:
   - `/company-news` → sentiment
   - `/stock/earnings` → EPS surprise
   - `/stock/metric` → PE, PB, ROE, margins, growth rates
   - `/stock/recommendation` → analyst buy/hold/sell counts
   - `/stock/insider-transactions` → Form 4 open-market purchases/sales
   - **NOT called**: `/stock/price-target` (403 on free tier)
5. Save to SQLite cache + in-memory `_MEM_CACHE`

## Concurrency limits (macOS fd exhaustion fix)
- `_MAX_CONCURRENT = 3` in `fundamentals.py` — outer semaphore
- Inner yfinance TPE: `max_workers=3`
- Inner Finnhub TPE: `max_workers=4`
- Outer Growth Report workers: `_WORKERS = 4` in `pages/2_Growth_Report.py`
- Total worst-case concurrent connections: ~21 (well under macOS 256 default)
- Both the page module AND the background daemon thread raise the fd limit to 65,536

## Finnhub rate limiter
`finnhub_client.py` uses a **sliding-window** rate limiter:
- Hard cap: 55 calls/minute
- Uses `_CALL_TIMES` deque + `_RATE_LOCK`
- Any thread that would exceed 55/min **blocks** (not dropped) until window clears
- With 4 Finnhub calls per stock × 3 concurrent stocks = 12 calls bursting out at once
- At 55/min cap, a 3-concurrent run takes ~0.65s/call-batch (fine)

## Scorer factors (scorer.py)
| Factor | Max pts |
|--------|---------|
| Analyst upside (price vs target) | 25 |
| Analyst rating (Finnhub weighted or yfinance string) | 20 |
| RSI oversold bounce | 15 |
| 1-month momentum | 10 |
| 3-month momentum | 10 |
| Price vs 50-day MA | 10 |
| Politician purchases (30d) | 10 |
| EPS growth | 5 |
| Free cash flow | 5 |
| Earnings acceleration | 5 |

Signal thresholds: ≥65 = **STRONG BUY**, ≥50 = **BUY**, ≥35 = **WATCH**, ≥20 = **NEUTRAL**, <20 = **AVOID**

## Finnhub recommendation scoring (scorer.py)
When `fh_rec_total >= 3`, uses weighted score:
```python
_weighted = (_fh_sb * 2 + _fh_b - _fh_s - _fh_ss * 2) / _fh_tot
# +12 for >= 1.5 (very bullish), +8 for >= 0.8, +5 for >= 0.2
# +2 for >= -0.2, -8 for >= -0.8, -15 otherwise (very bearish)
```
Falls back to yfinance `analyst_rating` string when `fh_rec_total < 3`.

## Job state system
- `JobState("growth_report")` / `JobState("portfolio")` — persistent job tracking
- `.job_growth_report.json` / `.job_portfolio.json` — state files (gitignored)
- States: `idle → running → done/cancelled/cancelling`
- Stale detection: job is stale if no `last_updated` within 10 minutes
- Always use `try/finally` around `_JOB.finish()` to prevent stuck "Running" state

## Email / notifications
- `email_config.json` — Gmail sender credentials (`sender_email`, `app_password`, `recipient_email`)
- `emailer.py` + `send_daily_report.py` — PDF report generation + SMTP send
- Cron-based daily schedule set via the Growth Report UI

## Superinvestor 13F (superinvestors.py)
SEC EDGAR, never Dataroma: their aggregation is their product, the filings are not.
Declare a User-Agent and stay under 10 req/s (a lock serialises calls).

CUSIP→ticker has no free table, so issuer names are matched against SEC's
`company_tickers.json`. Three rules, in order: exact normalised name, equal word
SET (filings and SEC disagree on order), then ≥0.75 token overlap with a UNIQUE
winner. **Never return a best guess** — a wrong ticker is a factual error in a
published video. Add abbreviations to `_ABBREV` rather than loosening the cutoff.

Aggregate per manager before counting: a fund files share classes and internal
managers as separate rows, which counted Buffett twice. Filter ETFs with
`is_fund_product()` — iShares/SPDR otherwise dominate the "most bought" list.

Cached 7 days (13F is quarterly). Tests stub every SEC call; the Video Kit's
`smart_money` loader is stubbed in tests too, or the suite would hit the network.

## Video rendering (render_video.py)
`build_narration(data)` writes the spoken track from `data.json`. **Never narrate
script.md**: it holds creator notes and blanks meant for a human editor.
Dependencies are OS-level only: `say` (macOS) and ffmpeg.

This ffmpeg build has no `drawtext` or `subtitles` filter (no libass/freetype), so
all on-screen text is drawn into the slide PNGs with matplotlib. An `.srt` is
written alongside for YouTube rather than burned in.

Charts take `progress` (0–1) for the reveal; `progress=1.0` is the full chart, so
every other caller and test is unaffected. `render_segment_frames()` renders only the
reveal frame by frame and then holds the last frame — rendering all 30fps would turn
a 23-second job into minutes.

`_fit()` wraps AND shrinks headline text: a fixed font size ran a long centred title
off both edges of the frame. Title slides also re-space themselves when the title wraps.

`_wrap()` must preserve existing newlines — it once re-flowed the earnings list
into one run-on line.

## Scheduling (macOS)
`setup_schedule.sh` installs `nightly.sh` as a LaunchAgent (`com.politiquant.nightly`).
Use launchd, never cron: cron drops runs that fall during sleep; launchd catches up on wake.

**Location constraint:** the project must stay out of `~/Documents`, `~/Desktop` and
`~/Downloads`. macOS TCC denies background agents access to those folders — the job dies
with `Operation not permitted` before it runs, with no permission prompt. Verified by test;
this is why the project lives at `~/politiquant`. Moving it back will silently break the
nightly job.

The venv stores absolute paths in `pyvenv.cfg` and in every `venv/bin/*` shebang, so moving
the project means rewriting those (or recreating the venv).

## Storage layout (two SQLite files — do not merge them)
| File | Module | Holds | Rebuildable? |
|------|--------|-------|--------------|
| `cache.db` | `cache_db.py` | Throwaway caches (fundamentals, sentiment, sector, party, committees) | Yes — safe to delete |
| `politiquant.db` | `store.py` | **Durable**: congressional trades + ML score history + trained model | Trades yes (~6 min rescan); **score history NO** |

Keep them separate: `cache.db` is the file people delete to "clear the cache", and
score history is months of accumulated training data that cannot be re-fetched.

JSON is still used for small config only (`watchlist.json`, `portfolio.json`,
`trump_holdings.json`, `.job_*.json`, the two filing-index caches).

Migration: `store.migrate_json()` runs on first `load_cache()` / `_load()`, imports
`cached_trades.json` + `score_history.json`, then renames them `*.migrated.bak`.
It is idempotent and never overwrites a non-empty table.

**Rules**
1. New durable data goes in `store.py`, never in a JSON file — a full-market scan
   writes ~7,000 rows/day, and whole-file rewrites do not scale (the old
   `score_history.json` grew ~1.7 GB/year and was rewritten on every save).
2. Always use absolute paths (`os.path.join(_DIR, ...)`). A relative path resolves
   against the launch folder, which silently split the data in two.
3. `predict_return()` must read only `store.get_model()` — it runs once per scored
   stock, so loading every record there would mean thousands of full table scans.

## Cache strategy
- Main cache: `cache.db` (SQLite, WAL mode) via `cache_db.py`
- In-memory layer: `_MEM_CACHE` dict in `fundamentals.py` (per-process, no size cap currently)
- Cache TTL: 24 hours for fundamentals; 7 days for institutional/insider
- Prune: `delete_old()` called 1-in-50 chance per write (deletes entries > 48h)
- **To force re-fetch**: bump `CACHE_VERSION` in `fundamentals.py`

## Test suite
```
tests/
  test_fundamentals_cache.py   ← patch paths: institutional_trades.fetch_institutional_data
  test_job_state.py            ← was_cancelled != is_done
  test_reddit_sentiment.py     ← error is swallowed in _search_subreddit (no assertIsNotNone)
  test_scorer.py
  test_finnhub_client.py
```
Run with: `python -m pytest tests/ -v`

## Published-content guardrails (video_kit.py + committees.py)
These exist because this output goes on YouTube, not just on screen:
1. **Never** put signal labels (STRONG BUY/BUY/AVOID) or ML return predictions in a script,
   Short, title, or description — `TestWordingGuardrails` fails the build if they appear.
2. Every Congress section states the up-to-45-day disclosure delay.
3. A committee/sector overlap is always paired with `committees.OVERLAP_CAVEAT`. Never phrase
   an overlap as insider trading; `TestCommitteeAttachment.test_no_accusation_wording` enforces
   that "insider" appears only inside the caveat itself.
4. Be conservative in `COMMITTEE_SECTORS`. A loose mapping produces confident-sounding but
   wrong claims in a published video; prefer a missed overlap to a false one.

## Yahoo rate limiting (fundamentals.py)
Yahoo throttles an IP after a few thousand `t.info` calls and yfinance raises
`YFRateLimitError`. A full-market scan reliably trips it.

Rules, learned from an incident that poisoned the cache for 24 hours:
1. **Never cache a failed fetch.** A throttled call returns no price; caching it
   makes every reader see a valid-looking stock with no data until the TTL expires.
   `fetch_fundamentals` now writes to the cache only when there is a price or no error.
2. **Record the failure.** A bare `except: info = {}` produced `price=None, error=None`,
   which callers skipped silently while reporting "0 errors".
3. **Stop early.** `is_rate_limited()` trips after `RATE_LIMIT_TRIP` (25) consecutive
   rate-limit errors. Long scans must check it and break — continuing extends the ban.
4. **Report skip reasons separately** (fetch error / no price / under MIN_PRICE).
   A scan that silently drops 95% of its universe must say so.

To recover after an incident, delete the priceless rows:
`DELETE FROM cache WHERE namespace='fundamentals'` for entries with no `current_price`.

## Backfilled training data (score_history.backfill_history)
`backfill_history()` reconstructs resolved records from past price windows, which is
how the model gets training data without waiting 30 days per batch. It applies
**today's fundamentals to past dates**, so those rows carry lookahead bias.

- `score_records.backfilled` marks them; `store.count_records(backfilled_only=True)` counts them.
- `train_model()` writes `n_backfilled` and `backfill_share` into the model dict.
- A backfill-heavy R² is NOT predictive accuracy. Never put it on screen as one,
  and never let it into a Video Kit script (the wording guardrails already ban
  ML predictions from published output).

## Common pitfalls to avoid
1. **Never call `/stock/price-target`** — it's 403 on the free Finnhub plan
2. **Always bump `CACHE_VERSION`** when adding new fields to `fetch_fundamentals()`
3. **Always use `try/finally` for `_JOB.finish()`** — otherwise the sidebar shows "Running" forever
4. **Never share `yf.Ticker()` instances across different stocks** — but DO reuse the same instance for multiple properties of the same stock (saves 6 extra HTTP sessions per stock)
5. **`except Exception: pass` in Finnhub block** is intentional (graceful degradation when no key) but means new endpoint failures are silent — test new endpoints directly before adding them
6. **`_WORKERS` comment** says "4×3=12 connections" — update the comment if you change `max_workers` in the inner TPE
