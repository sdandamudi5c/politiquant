#!/bin/bash
# ──────────────────────────────────────────────────────────────────────────────
# PolitiQuant — catch-up job for a laptop that is often closed.
#
# Nothing here depends on the machine being awake at a particular moment:
#   · congressional filings are fetched on a rolling 90-day window, so days
#     missed while the lid was shut are picked up on the next run;
#   · sector/sentiment figures are only needed when a video is built;
#   · ML history gaps can be rebuilt later with score_history.backfill_history().
#
# So launchd runs this whenever the Mac is awake, and these guards decide whether
# there is anything to do:
#
#   --auto     video job if a new week has started, ML job if a new day has (default)
#   --video    build this week's kit AND render the MP4 (~20 Yahoo requests)
#   --ml       score the congressional universe now (~1,600 Yahoo requests)
#   --market   Tier-1 full-market scan              (~50,000 requests — MANUAL ONLY;
#              this is what gets the machine rate-limited, so it is never scheduled)
#   --force    ignore the "already ran" guards
#
# Logs to nightly.log. Safe to run by hand at any time.
# ──────────────────────────────────────────────────────────────────────────────

set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$DIR/venv/bin/python3"
LOG="$DIR/nightly.log"
LOCK="$DIR/.nightly.lock"
STATE="$DIR/.state"
MAX_LOG_BYTES=$((10 * 1024 * 1024))     # 10 MB, then rotate to .log.old

MODE="auto"
FORCE=0
for arg in "$@"; do
    case "$arg" in
        --auto)   MODE="auto" ;;
        --video)  MODE="video" ;;
        --ml)     MODE="ml" ;;
        --market) MODE="market" ;;
        --force)  FORCE=1 ;;
        *) echo "Unknown option: $arg"; exit 2 ;;
    esac
done

mkdir -p "$STATE"
TODAY="$(date +%Y-%m-%d)"
THIS_WEEK="$(date +%G-W%V)"        # ISO year-week, so a new week starts Monday

if [ -f "$LOG" ] && [ "$(stat -f%z "$LOG" 2>/dev/null || echo 0)" -gt "$MAX_LOG_BYTES" ]; then
    mv -f "$LOG" "$LOG.old"
fi
exec >> "$LOG" 2>&1
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

# ── Decide what to do BEFORE taking the lock, so guarded wake-ups cost nothing ─
DO_VIDEO=0
DO_ML=0
DO_MARKET=0
case "$MODE" in
    video)  DO_VIDEO=1 ;;
    ml)     DO_ML=1 ;;
    market) DO_MARKET=1 ;;
    auto)
        [ "$(cat "$STATE/last_video" 2>/dev/null)" != "$THIS_WEEK" ] && DO_VIDEO=1
        [ "$(cat "$STATE/last_ml"    2>/dev/null)" != "$TODAY"     ] && DO_ML=1
        if [ "$FORCE" -eq 1 ]; then DO_VIDEO=1; DO_ML=1; fi
        ;;
esac

if [ "$MODE" = "auto" ] && [ "$DO_VIDEO" -eq 0 ] && [ "$DO_ML" -eq 0 ]; then
    exit 0          # already up to date — stay silent, launchd calls this hourly
fi

# ── Single instance ───────────────────────────────────────────────────────────
if ! mkdir "$LOCK" 2>/dev/null; then
    if [ -f "$LOCK/pid" ] && kill -0 "$(cat "$LOCK/pid")" 2>/dev/null; then
        log "SKIP — a run is already in progress (pid $(cat "$LOCK/pid"))."
        exit 0
    fi
    log "Clearing stale lock from a previous run."
    rm -rf "$LOCK"
    mkdir "$LOCK" || { log "ERROR — could not take the lock."; exit 1; }
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT INT TERM

if [ ! -x "$PYTHON" ]; then
    log "ERROR — no virtualenv at $PYTHON."
    exit 1
fi

START=$(date +%s)
log "===== start (mode=$MODE video=$DO_VIDEO ml=$DO_ML market=$DO_MARKET) ====="

# Wi-Fi is often not back yet in the first seconds after a wake.
for i in $(seq 1 30); do
    curl -s --max-time 5 -o /dev/null https://disclosures-clerk.house.gov && break
    if [ "$i" -eq 30 ]; then
        log "ERROR — no network after ~5 min. Nothing done; will retry at the next wake."
        exit 1
    fi
    sleep 10
done

cd "$DIR" || exit 1
STATUS=0

# ── Congressional filings — no Yahoo involved, so never rate-limited ──────────
if [ "$DO_MARKET" -eq 0 ]; then
    log "[1] Scanning House + Senate disclosures…"
    "$PYTHON" - <<'PY' || STATUS=1
from scraper import run_scan
trades, warnings = run_scan(years=[2024, 2025, 2026], days_back=90)
print(f"    {len(trades)} trades in store, {len(warnings)} warning(s)")
for w in warnings[:5]:
    print("    !", w)
PY
fi

# ── Weekly: build the Video Kit (~20 Yahoo requests) ──────────────────────────
if [ "$DO_VIDEO" -eq 1 ]; then
    log "[2] Building this week's Video Kit…"
    if "$PYTHON" - <<'PY'
import sys
import video_kit as vk
import render_video as rv
data = vk.collect_week_data()
kit = vk.build_kit(data)
c = data["congress"]
print(f"    {kit['zip']}")
print(f"    {c['filings']} filings · {c['buy_trades']} buys · {c['unique_politicians']} politicians")
# Render the finished MP4 too, so there is nothing left to do by hand.
res = rv.render_kit(kit["dir"])
print(f"    video: {res['video']} ({res['seconds']}s, {res['segments']} segments)")
if data.get("errors"):
    print(f"    data issues: {data['errors']}")
    sys.exit(1)
PY
    then
        echo "$THIS_WEEK" > "$STATE/last_video"
        log "    Video Kit done for $THIS_WEEK."
    else
        STATUS=1
        log "    Video Kit failed — week NOT marked done, so the next wake retries it."
    fi
fi

# ── Daily: score the congressional universe (~1,600 Yahoo requests) ───────────
if [ "$DO_ML" -eq 1 ]; then
    log "[3] Scoring congressional universe…"
    if "$PYTHON" "$DIR/daily_job.py"; then
        echo "$TODAY" > "$STATE/last_ml"
        log "    Scoring done for $TODAY."
    else
        STATUS=1
        log "    Scoring failed — day NOT marked done, so the next wake retries it."
    fi
fi

# ── Manual only: the full-market scan that causes the rate limiting ───────────
if [ "$DO_MARKET" -eq 1 ]; then
    log "[4] Tier-1 full-market scan (manual). This is the one that risks a ban."
    "$PYTHON" "$DIR/scan_market_job.py" tier1 || STATUS=1
fi

"$PYTHON" - <<'PY'
import store
print(f"    store: {store.count_trades()} trades · {store.count_records()} score records "
      f"({store.count_records(completed_only=True)} resolved)")
PY

MINS=$(( ($(date +%s) - START) / 60 ))
if [ "$STATUS" -eq 0 ]; then
    log "===== OK in ${MINS} min ====="
else
    log "===== FINISHED WITH ERRORS in ${MINS} min ====="
fi
exit "$STATUS"
