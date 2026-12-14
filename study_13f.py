"""
What actually happened after a 13F filing became public.

The honest alternative to "Burry bought it, so it goes up". For every new or
increased position a tracked manager disclosed, this measures the stock's return
from the FILING DATE — the first day anyone could act on it — over the next 30
and 90 days, against SPY over the identical window.

Run it:
    python3 study_13f.py                 # 8 quarters, all tracked funds
    python3 study_13f.py --quarters 12
    python3 study_13f.py --fund scion

Method, and its limits
----------------------
* **Filing date, not period end.** A 13F covers a quarter that ended up to 45
  days earlier. Measuring from the quarter end would credit the manager with
  returns nobody could have captured.
* **Excess return vs SPY** over the same calendar window. A 9% gain in a quarter
  when SPY rose 11% is underperformance, and raw returns hide that.
* **Median alongside mean.** One Nvidia can carry an average on its own.
* **Selection bias is real and unfixable here.** These managers are tracked
  because they are famous *today*, which is survivorship. A manager who blew up
  is not in the list. Treat the result as description, not as evidence a
  strategy works.
* Prices come from one bulk download, so the study costs a couple of requests
  rather than thousands.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

import superinvestors as si

BENCHMARK = "SPY"
HORIZONS = (30, 90)        # calendar days after the filing date


def collect_disclosures(fund_keys: list = None, quarters: int = 8,
                        progress=None) -> list[dict]:
    """
    Every new/increased position disclosed in the last `quarters` filings.

    [{fund, manager, ticker, filed, period, action, value}]
    """
    out = []
    for key in (fund_keys or list(si.FUNDS)):
        fund = si.FUNDS[key]
        if progress:
            progress(fund["name"])
        filings = si.list_filings(key, limit=quarters + 1)
        if len(filings) < 2:
            continue
        for newer, older in zip(filings, filings[1:]):
            current = si.fetch_holdings(key, newer["accession"])
            previous = si.fetch_holdings(key, older["accession"])
            if not current or not previous:
                continue
            changes = si.diff_holdings(current, previous)
            for action in ("new", "added"):
                for row in changes[action]:
                    if not row.get("ticker") or si.is_fund_product(row["issuer"]):
                        continue
                    out.append({
                        "fund": fund["name"], "manager": fund["manager"],
                        "ticker": row["ticker"], "issuer": row["issuer"],
                        "filed": newer["filed"], "period": newer["period"],
                        "action": action, "value": row["value"],
                    })
    return out


def fetch_prices(tickers: list, start: date, end: date) -> pd.DataFrame:
    """Adjusted closes for every ticker plus the benchmark, in one download."""
    import yfinance as yf
    symbols = sorted({t for t in tickers if t} | {BENCHMARK})
    raw = yf.download(symbols, start=start.isoformat(), end=end.isoformat(),
                      progress=False, auto_adjust=True, group_by="ticker",
                      threads=False)
    closes = {}
    for sym in symbols:
        try:
            series = raw[sym]["Close"].dropna() if len(symbols) > 1 else raw["Close"].dropna()
            if len(series):
                closes[sym] = series
        except Exception:
            continue
    return pd.DataFrame(closes)


def _price_on_or_after(series: pd.Series, when: date) -> "float | None":
    """First traded price on/after `when` — filings land on non-trading days."""
    try:
        idx = series.index[series.index >= pd.Timestamp(when)]
        return float(series.loc[idx[0]]) if len(idx) else None
    except Exception:
        return None


def measure(disclosures: list[dict], prices: pd.DataFrame,
            horizons: tuple = HORIZONS) -> list[dict]:
    """Attach the stock's and SPY's return over each horizon to every row."""
    bench = prices[BENCHMARK] if BENCHMARK in prices else None
    rows = []
    for d in disclosures:
        if d["ticker"] not in prices:
            continue
        series = prices[d["ticker"]].dropna()
        filed = datetime.strptime(d["filed"], "%Y-%m-%d").date()
        p0 = _price_on_or_after(series, filed)
        b0 = _price_on_or_after(bench, filed) if bench is not None else None
        if not p0:
            continue
        row = dict(d)
        kept = False
        for h in horizons:
            p1 = _price_on_or_after(series, filed + timedelta(days=h))
            if not p1:
                row[f"ret_{h}"] = None
                row[f"excess_{h}"] = None
                continue
            stock = (p1 - p0) / p0 * 100
            row[f"ret_{h}"] = round(stock, 2)
            b1 = _price_on_or_after(bench, filed + timedelta(days=h)) if b0 else None
            row[f"excess_{h}"] = round(stock - (b1 - b0) / b0 * 100, 2) if b1 else None
            kept = True
        if kept:
            rows.append(row)
    return rows


def _stats(values: list) -> dict:
    vals = [v for v in values if v is not None]
    if not vals:
        return {"n": 0}
    arr = np.array(vals, dtype=float)
    return {"n": len(vals), "mean": round(float(arr.mean()), 2),
            "median": round(float(np.median(arr)), 2),
            "win_rate": round(float((arr > 0).mean() * 100), 1),
            "best": round(float(arr.max()), 1), "worst": round(float(arr.min()), 1)}


def summarise(rows: list[dict], horizons: tuple = HORIZONS) -> dict:
    """Overall, per manager and per action — raw and excess."""
    out = {"n_disclosures": len(rows), "horizons": {}}
    for h in horizons:
        out["horizons"][h] = {
            "raw": _stats([r.get(f"ret_{h}") for r in rows]),
            "excess": _stats([r.get(f"excess_{h}") for r in rows]),
            "by_action": {
                a: _stats([r.get(f"excess_{h}") for r in rows if r["action"] == a])
                for a in ("new", "added")},
            "by_manager": {
                m: _stats([r.get(f"excess_{h}") for r in rows if r["manager"] == m])
                for m in sorted({r["manager"] for r in rows})},
        }
    return out


def run_study(fund_keys: list = None, quarters: int = 8, progress=None) -> dict:
    if progress:
        progress("reading 13F filings")
    disclosures = collect_disclosures(fund_keys, quarters, progress=progress)
    if not disclosures:
        return {"error": "no disclosures found"}

    filed_dates = [datetime.strptime(d["filed"], "%Y-%m-%d").date() for d in disclosures]
    start = min(filed_dates) - timedelta(days=10)
    end = min(date.today(), max(filed_dates) + timedelta(days=max(HORIZONS) + 10))
    tickers = sorted({d["ticker"] for d in disclosures})
    if progress:
        progress(f"downloading prices for {len(tickers)} tickers")
    prices = fetch_prices(tickers, start, end)

    if progress:
        progress("measuring returns")
    rows = measure(disclosures, prices)
    return {"disclosures": len(disclosures), "measured": len(rows),
            "window": [start.isoformat(), end.isoformat()],
            "rows": rows, "summary": summarise(rows),
            "caveat": si.DISCLOSURE_CAVEAT}


def _fmt(st: dict) -> str:
    if not st.get("n"):
        return "no data"
    return (f"n={st['n']:4}  median {st['median']:+6.2f}%  mean {st['mean']:+6.2f}%  "
            f"positive {st['win_rate']:4.1f}%")


def main(argv: list) -> int:
    quarters = 8
    if "--quarters" in argv:
        quarters = int(argv[argv.index("--quarters") + 1])
    funds = None
    if "--fund" in argv:
        funds = [argv[argv.index("--fund") + 1]]

    res = run_study(funds, quarters, progress=lambda m: print(f"  {m}…", flush=True))
    if res.get("error"):
        print(res["error"])
        return 1

    s = res["summary"]
    print(f"\n  {res['measured']} disclosures measured "
          f"(of {res['disclosures']} found), {res['window'][0]} to {res['window'][1]}\n")
    for h in HORIZONS:
        block = s["horizons"][h]
        print(f"  ── {h} days after the filing date ──")
        print(f"     stock return   {_fmt(block['raw'])}")
        print(f"     vs SPY         {_fmt(block['excess'])}")
        for action in ("new", "added"):
            print(f"       {action:6} vs SPY  {_fmt(block['by_action'][action])}")
        print()
    print("  By manager, 90-day excess return:")
    for m, st in sorted(s["horizons"][90]["by_manager"].items(),
                        key=lambda kv: -(kv[1].get("median") or -99)):
        if st.get("n"):
            print(f"     {m:26} {_fmt(st)}")
    print(f"\n  {res['caveat']}")
    print("  Survivorship: these managers are tracked because they are famous today.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
