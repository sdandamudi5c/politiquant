"""
PolitiQuant · Video Kit

Turns this week's PolitiQuant data into a ready-to-edit YouTube kit:

  video_kits/<YYYY-MM-DD>/
    script.md            long-form script (hook → data → scenarios → disclaimer)
    shorts.md            3 Shorts scripts cut from the same data
    titles.md            title, thumbnail-text and description ideas
    data.json            the raw numbers behind every line of the script
    charts/16x9/*.png    1920×1080 charts for the long video
    charts/9x16/*.png    1080×1920 charts for Shorts
  video_kits/<YYYY-MM-DD>.zip

Wording rules (kept on purpose — this content is published):
  - No BUY / SELL / STRONG BUY labels and no predicted returns.
  - Every Congress section states the up-to-45-day disclosure delay.
  - Every script ends with the "education, not financial advice" disclaimer.

Data loaders are injectable so the kit can be built (and tested) offline.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import defaultdict
from datetime import date, datetime, timedelta

_DIR = os.path.dirname(os.path.abspath(__file__))
KITS_DIR = os.path.join(_DIR, "video_kits")

DISCLAIMER = (
    "This video is for educational purposes only and is not financial advice. "
    "Congressional trades are public disclosures, often filed weeks after the trade. "
    "Do your own research before making any investment decision."
)

_PURCHASE_TYPES = {"purchase"}
_SALE_PREFIX = "sale"

# ── Small helpers ──────────────────────────────────────────────────────────────

def _parse_date(value) -> "date | None":
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()[:10]
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def parse_amount(text: str) -> "tuple[int, int]":
    """'$1,001 - $15,000' → (1001, 15000). 'Over $50,000,000' → (50000000, 50000000)."""
    nums = [int(n.replace(",", "")) for n in re.findall(r"\$?\s*([\d,]{3,})", text or "")]
    nums = [n for n in nums if n > 0]
    if not nums:
        return 0, 0
    return min(nums), max(nums)


def _money(n: float) -> str:
    if n >= 1_000_000:
        return f"${n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        return f"${n / 1_000:.0f}K"
    return f"${n:,.0f}"


def _pct(v: "float | None", signed: bool = True) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.1f}%" if signed else f"{v:.1f}%"


_TITLES = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Hon|Honorable)\b\.?\s*", re.I)


def clean_name(name: str) -> str:
    """'John J Mr McGuire' → 'John J McGuire' (House filings embed honorifics)."""
    return re.sub(r"\s+", " ", _TITLES.sub("", name or "")).strip() or "Unknown"


def _tx_kind(tx_type: str) -> str:
    t = (tx_type or "").strip().lower()
    if t in _PURCHASE_TYPES:
        return "buy"
    if t.startswith(_SALE_PREFIX):
        return "sell"
    return "other"


# ── Which stocks are worth putting on camera ──────────────────────────────────
# Congress files trades in foreign ordinaries and ADRs that a US retail viewer
# cannot sensibly act on (MRAAF, NOKBF, SNEJF, WUXIF all showed up in one week).
# Naming them as "what Congress is buying" makes the channel look careless.

MIN_FOCUS_PRICE = 5.0        # penny/sub-$5 names are not watchable content
MIN_FOCUS_ANALYSTS = 1       # no coverage means nothing to quote on screen


def is_foreign_otc(ticker: str) -> bool:
    """
    5-letter US OTC tickers ending in F (foreign ordinary) or Y (ADR).
    Deliberately narrow: 4-letter NASDAQ tickers and normal ADRs that trade on a
    real exchange with their own short symbol are untouched.
    """
    t = (ticker or "").upper()
    return len(t) == 5 and t[-1] in ("F", "Y")


def ticker_exclusion(ticker: str, profile: dict = None) -> "str | None":
    """Why this ticker should not headline a video, or None if it is fine."""
    if is_foreign_otc(ticker):
        return "foreign OTC listing"
    if profile:
        price = profile.get("price")
        if price is not None and price < MIN_FOCUS_PRICE:
            return f"trades under ${MIN_FOCUS_PRICE:.0f}"
        analysts = profile.get("analysts")
        if analysts is not None and analysts < MIN_FOCUS_ANALYSTS:
            return "no analyst coverage"
    return None


# ── Data assembly ──────────────────────────────────────────────────────────────

def summarize_congress(trades: list, start: date, end: date, top_n: int = 8) -> dict:
    """
    Aggregate trades DISCLOSED in [start, end] (the date the public could see them).
    Ranks tickers by number of distinct politicians buying, then by max amount.
    """
    in_window = []
    for t in trades or []:
        d = _parse_date(t.get("disclosure_date"))
        if d and start <= d <= end and t.get("ticker"):
            in_window.append(t)

    buys = defaultdict(lambda: {"politicians": set(), "parties": set(), "low": 0, "high": 0,
                                "trades": 0, "asset_name": "", "details": []})
    sells = defaultdict(lambda: {"politicians": set(), "trades": 0})
    lags = []

    for t in in_window:
        kind = _tx_kind(t.get("transaction_type"))
        tk = t["ticker"].upper()
        name = clean_name(t.get("name"))
        tx_d = _parse_date(t.get("transaction_date"))
        disc_d = _parse_date(t.get("disclosure_date"))
        if tx_d and disc_d and disc_d >= tx_d:
            lags.append((disc_d - tx_d).days)
        if kind == "buy":
            b = buys[tk]
            lo, hi = parse_amount(t.get("amount", ""))
            b["politicians"].add(name)
            b["parties"].add(t.get("party") or "?")
            b["low"] += lo
            b["high"] += hi
            b["trades"] += 1
            b["asset_name"] = b["asset_name"] or t.get("asset_name", "")
            b["details"].append({
                "name": name, "party": t.get("party") or "?", "chamber": t.get("chamber", ""),
                "amount": t.get("amount", ""),
                "transaction_date": tx_d.isoformat() if tx_d else None,
                "disclosure_date": disc_d.isoformat() if disc_d else None,
            })
        elif kind == "sell":
            sells[tk]["politicians"].add(name)
            sells[tk]["trades"] += 1

    excluded = sorted({tk for tk in buys if is_foreign_otc(tk)})

    def _row(tk, b):
        parties = sorted(p for p in b["parties"] if p in ("D", "R", "I"))
        return {
            "ticker": tk,
            "asset_name": b["asset_name"],
            "politician_count": len(b["politicians"]),
            "politicians": sorted(b["politicians"]),
            "parties": parties,
            "bipartisan": "D" in parties and "R" in parties,
            "trade_count": b["trades"],
            "amount_low": b["low"],
            "amount_high": b["high"],
            "details": sorted(b["details"], key=lambda x: x["disclosure_date"] or "", reverse=True),
        }

    top_buys = sorted((_row(tk, b) for tk, b in buys.items() if not is_foreign_otc(tk)),
                      key=lambda r: (r["politician_count"], r["amount_high"], r["trade_count"]),
                      reverse=True)[:top_n]
    top_sells = sorted(({"ticker": tk, "politician_count": len(s["politicians"]),
                         "trade_count": s["trades"]} for tk, s in sells.items()),
                       key=lambda r: (r["politician_count"], r["trade_count"]), reverse=True)[:5]

    lags.sort()
    return {
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "filings": len(in_window),
        "buy_trades": sum(b["trades"] for b in buys.values()),
        "sell_trades": sum(s["trades"] for s in sells.values()),
        "unique_politicians": len({clean_name(t.get("name")) for t in in_window}),
        "median_disclosure_lag_days": lags[len(lags) // 2] if lags else None,
        "top_buys": top_buys,
        "top_sells": top_sells,
        "excluded_tickers": excluded,     # foreign OTC, kept out of the ranking
        "filtered_out": [],               # filled once prices/coverage are known
    }


def summarize_sectors(rotation: dict) -> dict:
    """Weekly (5-day) leaders and laggards from fetch_sector_rotation() output."""
    rows = []
    for name, s in (rotation or {}).get("sectors", {}).items():
        if s.get("ret_5d") is not None:
            rows.append({"sector": name, "etf": s.get("etf"), "ret_5d": s["ret_5d"],
                         "ret_30d": s.get("ret_30d"), "momentum": s.get("momentum")})
    rows.sort(key=lambda r: r["ret_5d"], reverse=True)
    up = [r for r in rows if r["ret_5d"] > 0]
    down = [r for r in reversed(rows) if r["ret_5d"] < 0]
    return {
        "all": rows,
        "leaders": up[:3],                 # only sectors that actually rose
        "laggards": down[:3],              # only sectors that actually fell, worst first
        "up_count": len(up),
        "down_count": len(down),
        "spy_30d": (rotation or {}).get("spy_30d"),
        "error": (rotation or {}).get("error"),
    }


def _strip_emoji(text):
    """'😨 Fear' → 'Fear' (chart fonts have no emoji glyphs; scripts are read aloud)."""
    if not text:
        return text
    return re.sub(r"[^\w\s&%+\-–().,/:]", "", str(text)).strip()


def summarize_sentiment(sent: dict) -> dict:
    sent = sent or {}
    return {
        "score": sent.get("score"),
        "label": _strip_emoji(sent.get("label")),
        "signals": [{"name": s.get("name"), "score": s.get("score"), "detail": s.get("detail")}
                    for s in sent.get("signals", [])],
        "error": sent.get("error"),
    }


def summarize_macro(macro: dict) -> dict:
    macro = macro or {}
    keys = ("fed_funds_rate", "treasury_10y", "yield_curve", "unemployment", "cpi_yoy_pct",
            "rate_direction")
    out = {k: macro.get(k) for k in keys}
    out["error"] = macro.get("error")
    return out


def pick_focus_stock(top_buys: list, earnings: dict, as_of: date) -> "dict | None":
    """
    Choose the one stock the video should be built around, and say why.

    Priority, highest first:
      1. a committee whose remit covers the stock's sector bought it
      2. several politicians bought it (both parties counts for more)
      3. the money involved
      4. earnings inside a week, which makes it timely

    Returns {"ticker", "score", "reasons": [...], "row": row} or None.
    """
    best = None
    for row in top_buys:
        reasons, score = [], 0.0

        if row.get("overlaps"):
            o = row["overlaps"][0]
            score += 100
            reasons.append(f"{o['name']} sits on the {o['committees'][0]} committee, "
                           f"which covers {row['ticker']}'s sector")

        sm = row.get("smart_money") or []
        if sm:
            score += 60 + 15 * len(sm)
            names = ", ".join(f["manager"] for f in sm[:3])
            reasons.append(f"{names} bought it too, according to the latest 13F filings")

        n = row.get("politician_count", 0)
        if n > 1:
            score += 30 + 10 * n
            reasons.append(f"{n} politicians bought it"
                           + (", from both parties" if row.get("bipartisan") else ""))
            if row.get("bipartisan"):
                score += 25

        high = row.get("amount_high") or 0
        if high >= 100_000:
            score += 25
            reasons.append(f"a large position, up to {_money(high)}")
        elif high >= 50_000:
            score += 12

        edate = earnings.get(row["ticker"])
        if edate:
            d = _parse_date(edate)
            if d:
                days = (d - as_of).days
                if 0 <= days <= 7:
                    score += 40
                    reasons.append(f"earnings in {days} day{'s' if days != 1 else ''}")
                elif 0 <= days <= 21:
                    score += 15
                    reasons.append(f"earnings on {_fmt_day(edate)}")

        if score and (best is None or score > best["score"]):
            best = {"ticker": row["ticker"], "score": round(score, 1),
                    "reasons": reasons, "row": row}

    # Nothing stood out: fall back to the top of the ranking so the kit still works.
    if best is None and top_buys:
        row = top_buys[0]
        best = {"ticker": row["ticker"], "score": 0.0, "row": row,
                "reasons": ["the most-bought stock this week"]}
    return best


def _default_loaders() -> dict:
    """Real data sources. Imported lazily so offline/test use needs none of them."""
    def trades():
        from scraper import load_cache
        rows = load_cache()
        try:
            from party_lookup import enrich_trades
            rows = enrich_trades(rows)
        except Exception:
            pass
        return rows

    def sectors():
        from sector_rotation import fetch_sector_rotation
        return fetch_sector_rotation()

    def sentiment():
        from market_sentiment import fetch_market_sentiment
        return fetch_market_sentiment()

    def macro():
        from macro_data import fetch_macro
        return fetch_macro()

    def profiles_for(tickers):
        """
        {ticker: {sector, industry, price, analysts}} — what the picker needs.
        Sector/industry are cached 30 days (they rarely change); price is taken
        from the same response rather than costing a second request.
        """
        import cache_db as _cdb
        import yfinance as yf
        out = {}
        for tk in tickers:
            hit = _cdb.get("ticker_sector", tk)
            if hit and hit.get("sector") is not None:
                out[tk] = dict(hit)
                continue
            try:
                info = yf.Ticker(tk).info or {}
                row = {"sector": info.get("sector"),
                       "industry": info.get("industry"),
                       "price": info.get("currentPrice") or info.get("regularMarketPrice"),
                       "analysts": info.get("numberOfAnalystOpinions")}
                if row["sector"] is not None:          # never cache a throttled miss
                    _cdb.set("ticker_sector", tk, row)
                out[tk] = row
            except Exception:
                continue
        return out

    def smart_money(tickers):
        """Tracked 13F managers who bought the same stocks, keyed by ticker."""
        from superinvestors import most_bought
        wanted = {t.upper() for t in tickers if t}
        return {r["ticker"]: r for r in most_bought()
                if (r.get("ticker") or "").upper() in wanted}

    def committee_lookup():
        from committees import get_lookup
        return get_lookup()

    def earnings(tickers):
        """Next earnings date per ticker via yfinance (free). Best effort."""
        import yfinance as yf
        out = {}
        for tk in tickers:
            try:
                cal = yf.Ticker(tk).calendar
                dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
                if dates:
                    d = _parse_date(dates[0])
                    if d:
                        out[tk] = d.isoformat()
            except Exception:
                continue
        return out

    return {"trades": trades, "sectors": sectors, "sentiment": sentiment,
            "macro": macro, "earnings": earnings, "profiles_for": profiles_for,
            "committee_lookup": committee_lookup, "smart_money": smart_money}


def attach_committees(top_buys: list, profiles: dict, lookup: dict) -> int:
    """
    Add committee seats to each buy row, and flag where a member's committee
    oversees that stock's sector. Returns how many rows got an overlap.

    Mutates each row: adds "sector", "industry", "committees" (name → labels)
    and "overlaps" (list of {name, committees, sentence}). A factual link
    between two public records — never an accusation; see OVERLAP_CAVEAT.
    """
    from committees import committee_labels, find_overlap, overlap_sentence
    flagged = 0
    for row in top_buys:
        prof = profiles.get(row["ticker"]) or {}
        sector, industry = prof.get("sector"), prof.get("industry")
        row["sector"], row["industry"] = sector, industry
        row["price"], row["analysts"] = prof.get("price"), prof.get("analysts")
        row["committees"], row["overlaps"] = {}, []
        for name in row["politicians"]:
            labels = committee_labels(name, lookup)
            if labels:
                row["committees"][name] = labels
            hits = find_overlap(name, sector, industry, lookup)
            if hits:
                row["overlaps"].append({
                    "name": name,
                    "committees": sorted({h["short"] for h in hits}),
                    "matched_on": hits[0]["matched_on"],
                    "sentence": overlap_sentence(name, row["ticker"], hits),
                })
        if row["overlaps"]:
            flagged += 1
    return flagged


def collect_week_data(as_of: "date | None" = None, days: int = 7, include_earnings: bool = True,
                      loaders: "dict | None" = None, progress=None) -> dict:
    """Gather everything the kit needs. Each source fails soft and records its error."""
    as_of = as_of or date.today()
    start = as_of - timedelta(days=days - 1)
    ld = {**_default_loaders(), **(loaders or {})}
    errors = {}

    def _step(label, fn, default):
        if progress:
            progress(label)
        try:
            return fn()
        except Exception as e:  # one broken source must not kill the kit
            errors[label] = str(e)
            return default

    trades = _step("Congress trades", ld["trades"], [])
    congress = summarize_congress(trades, start, as_of)
    sectors = summarize_sectors(_step("Sector rotation", ld["sectors"], {}))
    sentiment = summarize_sentiment(_step("Fear & Greed", ld["sentiment"], {}))
    macro = summarize_macro(_step("Macro (FRED)", ld["macro"], {}))

    if congress["top_buys"]:
        tickers = [r["ticker"] for r in congress["top_buys"]]
        profiles = _step("Stock profiles", lambda: ld["profiles_for"](tickers), {})
        lookup = _step("Committee membership", ld["committee_lookup"], {})
        if lookup:
            _step("Committee overlaps",
                  lambda: attach_committees(congress["top_buys"], profiles, lookup), None)
        # Drop anything not worth naming on camera, keeping a record of why.
        keep, dropped = [], list(congress.get("filtered_out") or [])
        for row in congress["top_buys"]:
            why = ticker_exclusion(row["ticker"], profiles.get(row["ticker"]))
            (dropped if why else keep).append(
                {"ticker": row["ticker"], "reason": why} if why else row)
        congress["top_buys"], congress["filtered_out"] = keep, dropped

        # Which of these did a tracked fund manager also buy? Congress and a
        # named investor landing on the same stock is the strongest hook there is.
        sm = _step("Smart money (13F)",
                   lambda: ld["smart_money"]([r["ticker"] for r in congress["top_buys"]]), {})
        for row in congress["top_buys"]:
            hit = (sm or {}).get(row["ticker"])
            row["smart_money"] = ([{"manager": f["manager"], "action": f["action"]}
                                   for f in hit["funds"]] if hit else [])

    earnings = {}
    if include_earnings and congress["top_buys"]:
        tickers = [r["ticker"] for r in congress["top_buys"]]
        raw = _step("Earnings dates", lambda: ld["earnings"](tickers), {})
        horizon = as_of + timedelta(days=60)
        earnings = {tk: d for tk, d in (raw or {}).items()
                    if (pd := _parse_date(d)) and as_of <= pd <= horizon}

    focus = pick_focus_stock(congress["top_buys"], earnings, as_of)

    return {
        "as_of": as_of.isoformat(),
        "focus": {k: v for k, v in focus.items() if k != "row"} if focus else None,
        "window_days": days,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "congress": congress,
        "sectors": sectors,
        "sentiment": sentiment,
        "macro": macro,
        "earnings_next_60d": earnings,
        "errors": errors,
    }


# ── Script writing (template-based, no paid LLM) ───────────────────────────────

_PARTY_WORD = {"D": "Democrat", "R": "Republican", "I": "Independent"}


def _party_phrase(row: dict) -> str:
    if row["bipartisan"]:
        return "members of both parties"
    if len(row["parties"]) == 1:
        word = _PARTY_WORD[row["parties"][0]]
        return f"{'a ' + word if row['politician_count'] == 1 else word + 's'}"
    return "a member of Congress" if row["politician_count"] == 1 else "members of Congress"


def _buy_line(row: dict) -> str:
    n = row["politician_count"]
    who = f"{n} politicians" if n > 1 else row["politicians"][0]
    name = f" ({row['asset_name']})" if row["asset_name"] else ""
    rng = f"{_money(row['amount_low'])}–{_money(row['amount_high'])}"
    n_tr = row["trade_count"]
    worth = f"worth a combined {rng}" if n_tr > 1 else f"worth {rng}"
    smart = ""
    if row.get("smart_money"):
        who = ", ".join(f"{f['manager']} ({f['action']})" for f in row["smart_money"][:3])
        smart = f" Also bought by: {who}."
    seats = ""
    if row.get("committees"):
        if row["politician_count"] == 1:
            only = next(iter(row["committees"].values()))
            seats = f" Committees: {', '.join(only[:3])}."
        else:
            seats = " Committees: " + "; ".join(
                f"{n} ({', '.join(ls[:2])})" for n, ls in list(row["committees"].items())[:3]) + "."
    return (f"**{row['ticker']}**{name}: {who}, {_party_phrase(row)}, "
            f"disclosed {_plural(n_tr, 'purchase')} {worth}.{seats}{smart}")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _sentiment_sentence(s: dict) -> str:
    if s.get("score") is None:
        return "Our Fear & Greed gauge wasn't available this week."
    return (f"Our Fear & Greed gauge reads **{s['score']:.0f} out of 100: {s['label']}**. "
            "It combines volatility, momentum, market breadth, junk-bond demand and "
            "safe-haven flows.")


def _macro_sentence(m: dict) -> str:
    parts = []
    if m.get("fed_funds_rate") is not None:
        direction = {"cutting": "and the Fed has been cutting", "cutting_fast": "after several cuts in a row",
                     "hiking": "and the Fed has been raising rates", "hiking_fast": "after several hikes in a row",
                     "stable": "and rates are on hold"}.get(m.get("rate_direction"), "")
        parts.append(f"the Fed funds rate is {m['fed_funds_rate']:.2f}% {direction}".strip())
    if m.get("cpi_yoy_pct") is not None:
        parts.append(f"inflation is running at {m['cpi_yoy_pct']:.1f}% a year")
    if m.get("treasury_10y") is not None:
        parts.append(f"the 10-year Treasury yields {m['treasury_10y']:.2f}%")
    if not parts:
        return ""
    return "For the big picture: " + ", ".join(parts) + "."


def build_script(data: dict, channel_name: str = "") -> str:
    c, s, sent, m = data["congress"], data["sectors"], data["sentiment"], data["macro"]
    week = f"{_fmt_day(c['window_start'])} – {_fmt_day(c['window_end'])}"
    top = c["top_buys"]
    focus = data.get("focus")
    lead = next((r for r in top if r["ticker"] == focus["ticker"]), None) if focus else None
    lead = lead or (top[0] if top else None)
    lag = c.get("median_disclosure_lag_days")
    lag_line = (f"The median gap between trade and disclosure this week was **{lag} days**, "
                "so these are not real-time moves.") if lag is not None else ""

    lines = [f"# Weekly script: Congress trades and the market ({week})", "",
             f"_Generated {data['generated_at']} by PolitiQuant. Check every number against "
             "the linked filings before recording._", ""]

    # HOOK
    lines += ["## 0:00 Hook", ""]
    if lead and lead.get("overlaps"):
        o = lead["overlaps"][0]
        lines.append(f"> A member of the {o['committees'][0]} committee just disclosed buying "
                     f"**{lead['ticker']}** — a company their committee oversees. "
                     "Here is everything Congress bought this week.")
    elif lead and lead["politician_count"] > 1:
        lines.append(f"> {lead['politician_count']} members of Congress just disclosed buying "
                     f"**{lead['ticker']}**. What else did they buy this week, and what is the "
                     "market telling us? Let's look at the data.")
    elif lead:
        lines.append(f"> A member of Congress just disclosed a {_money(lead['amount_high'])} "
                     f"bet on **{lead['ticker']}**. Here's everything Congress bought this week, "
                     "and what the market is doing around it.")
    else:
        lines.append("> Congress was quiet this week, but the market wasn't. Here's what moved "
                     "and what to watch next.")
    lines.append("")

    # CONGRESS
    lines += ["## 0:20 What Congress disclosed this week", "",
              f"This week, {_plural(c['unique_politicians'], 'politician')} filed "
              f"{_plural(c['filings'], 'trade')}: {_plural(c['buy_trades'], 'purchase')} and "
              f"{_plural(c['sell_trades'], 'sale')}.", ""]
    if top:
        lines.append("The most-bought stocks:")
        lines += [f"- {_buy_line(r)}" for r in top[:5]]
        lines.append("")
        bip = [r["ticker"] for r in top if r["bipartisan"]]
        if bip:
            lines += [f"Bought by **both parties**: {', '.join(bip)}. When Democrats and "
                      "Republicans buy the same stock, it's worth a closer look, though it "
                      "doesn't mean the stock will go up.", ""]
    ovl = [r for r in top if r.get("overlaps")]
    if ovl:
        lines += ["**Committee overlaps** (the strongest talking point of the week):", ""]
        for r in ovl[:4]:
            for o in r["overlaps"]:
                lines.append(f"- {o['sentence']}")
        from committees import OVERLAP_CAVEAT
        lines += ["", f"⚠️ Say this out loud: {OVERLAP_CAVEAT}", ""]

    if c["top_sells"]:
        lines += ["Most-sold: " + ", ".join(f"{r['ticker']} ({r['trade_count']})"
                                            for r in c["top_sells"][:3]) + ".", ""]
    lines += [f"⚠️ Say on screen: members of Congress have up to 45 days to report a trade. "
              f"{lag_line}", ""]

    if focus and focus.get("reasons"):
        lines += [f"**Focus stock: {focus['ticker']}** — why this one:", ""]
        lines += [f"- {r}" for r in focus["reasons"]]
        lines.append("")

    if c.get("filtered_out") or c.get("excluded_tickers"):
        dropped = [f"{d['ticker']} ({d['reason']})" for d in (c.get("filtered_out") or [])]
        dropped += [f"{t} (foreign OTC listing)" for t in (c.get("excluded_tickers") or [])]
        if dropped:
            lines += [f"_Left out on purpose: {', '.join(dropped[:6])}. "
                      "Not worth naming on camera — a US viewer cannot sensibly act on them._", ""]

    # SECTORS
    lines += ["## 2:30 Where the money moved: sectors", ""]
    if s["all"]:
        fmt = lambda rs: ", ".join(f"{r['sector']} ({_pct(r['ret_5d'])})" for r in rs)
        n_all = len(s["all"])
        if s["down_count"] == n_all:
            lines.append(f"A tough week: **all {n_all} sectors fell**. "
                         f"Held up best: {fmt(s['all'][:3])}.")
        elif s["up_count"] == n_all:
            lines.append(f"A strong week: **all {n_all} sectors rose**, led by {fmt(s['leaders'])}.")
        else:
            lines.append(f"{s['up_count']} of {n_all} sectors rose this week. "
                         f"Up: **{fmt(s['leaders'])}**.")
        if s["laggards"] and s["up_count"] != n_all:
            lines.append(f"Biggest drops: **{fmt(s['laggards'])}**.")
        lines += ["", "_Talking point: does Congress buying line up with the hot sectors, or go against them?_", ""]
        congress_sectors_hint = _overlap_hint(top, s)
        if congress_sectors_hint:
            lines += [congress_sectors_hint, ""]
    else:
        lines += ["_Sector data unavailable. Check the Sector Rotation page._", ""]

    # SENTIMENT + MACRO
    lines += ["## 4:00 Market mood and the big picture", "", _sentiment_sentence(sent)]
    ms = _macro_sentence(m)
    if ms:
        lines += ["", ms]
    lines.append("")

    # WATCHLIST / SCENARIOS
    lines += ["## 5:30 What to watch next", ""]
    if data.get("earnings_next_60d"):
        lines.append("Upcoming earnings for stocks Congress bought (next 60 days):")
        lines += [f"- **{tk}**: {_fmt_day(d)}"
                  for tk, d in sorted(data["earnings_next_60d"].items(), key=lambda kv: kv[1])]
        lines.append("")
    if lead:
        lines += [f"Three scenarios for **{lead['ticker']}** (fill in levels from the Stock Research page):", "",
                  f"- **Bull case:** if [catalyst, e.g. strong earnings or guidance], {lead['ticker']} could revisit [recent high $___].",
                  f"- **Base case:** if results land in line, it may trade between [$___] and [$___].",
                  f"- **Bear case:** if [risk, e.g. weak guidance or sector sell-off], it could test support near [$___].",
                  "", "_Quote analyst targets by source (\"the average analyst target is…\"). "
                  "Don't show PolitiQuant signal labels or ML return predictions on screen._", ""]

    # OUTRO
    lines += ["## 7:00 Outro", "",
              "> That's the week. Which of these trades surprised you? Tell me in the comments. "
              "Subscribe for a new breakdown every week" + (f" on {channel_name}" if channel_name else "") + ".",
              "", "## Disclaimer (on screen + read aloud)", "", f"> {DISCLAIMER}", ""]
    return "\n".join(lines)


def _overlap_hint(top: list, sectors: dict) -> str:
    # Sector per ticker isn't in the trade feed; leave a prompt rather than guess.
    if not top:
        return ""
    return (f"_Check: which sectors are {', '.join(r['ticker'] for r in top[:3])} in? "
            "Mention whether they sit in a leading or lagging sector._")


def build_shorts(data: dict) -> str:
    c, s, sent = data["congress"], data["sectors"], data["sentiment"]
    out = ["# Shorts scripts (30–45 seconds each)", ""]
    n = 1
    focus = data.get("focus")
    ovl = next(((r, o) for r in c["top_buys"] for o in r.get("overlaps", [])), None)
    if ovl:
        from committees import OVERLAP_CAVEAT
        row, o = ovl
        out += [f"## Short {n}: Committee overlap", "",
                f"> Hook: \"A member of the {o['committees'][0]} committee just disclosed "
                f"buying {row['ticker']}.\"",
                f"> {o['sentence']}",
                f"> {OVERLAP_CAVEAT}",
                "> Full breakdown of every trade this week on the channel.", ""]
        n += 1
    if c["top_buys"]:
        r = next((x for x in c["top_buys"] if focus and x["ticker"] == focus["ticker"]),
                 c["top_buys"][0])
        out += [f"## Short {n}: Congress's top buy", "",
                f"> Hook: \"Congress just disclosed buying {r['ticker']}.\"",
                f"> {_buy_line(r).replace('**', '')}",
                "> Remember: they can file up to 45 days after the trade, so this isn't a "
                "real-time tip. Follow for the full weekly breakdown.",
                f"> _On screen: {DISCLAIMER.split('.')[0]}._", ""]
        n += 1
    if s["leaders"] and s["laggards"]:
        hot, cold = s["leaders"][0], s["laggards"][0]
        out += [f"## Short {n}: Hot and cold sectors", "",
                f"> Hook: \"{hot['sector']} was the hottest sector this week.\"",
                f"> {hot['sector']} rose {abs(hot['ret_5d']):.1f}% in five days, while "
                f"{cold['sector']} fell {abs(cold['ret_5d']):.1f}%.",
                "> Money is rotating. Here's the full heat map (show chart).", ""]
        n += 1
    if sent.get("score") is not None:
        out += [f"## Short {n}: Is the market scared or greedy?", "",
                f"> Hook: \"The market's mood score is {sent['score']:.0f} out of 100.\"",
                f"> That's {sent['label']}. Here's what's driving it: "
                + "; ".join(f"{x['name']}: {x['detail']}" for x in sent["signals"][:3]) + ".",
                "> Not a prediction, just a temperature check. Follow for weekly updates.", ""]
    return "\n".join(out)


def build_titles(data: dict) -> str:
    c, s, sent = data["congress"], data["sectors"], data["sentiment"]
    week = _fmt_day(c["window_end"])
    top = c["top_buys"]
    tks = [r["ticker"] for r in top[:3]]
    focus = data.get("focus")
    titles = [f"What Congress Bought This Week ({week})"]
    if focus and focus.get("reasons"):
        titles.insert(0, f"Why Congress Is Buying {focus['ticker']} ({week})")
    ovl = next(((r, o) for r in top for o in r.get("overlaps", [])), None)
    if ovl:
        row, o = ovl
        titles.append(f"A {o['committees'][0]} Committee Member Bought {row['ticker']}. "
                      "Here's What the Filings Show")
    if top:
        titles.append(f"{top[0]['politician_count']} Politicians Just Bought {top[0]['ticker']}. Here's the Data"
                      if top[0]["politician_count"] > 1 else
                      f"Congress Just Disclosed a {_money(top[0]['amount_high'])} {top[0]['ticker']} Trade")
    if len(tks) >= 3:
        titles.append(f"Congress Is Buying {tks[0]}, {tks[1]} and {tks[2]}: Here's Why It Matters")
    if s["leaders"]:
        titles.append(f"Money Is Rotating Into {s['leaders'][0]['sector']}: Weekly Market Breakdown")
    if sent.get("score") is not None:
        titles.append(f"Market Mood: {sent['label']} ({sent['score']:.0f}/100). What Congress Did Next")

    thumbs = ["CONGRESS IS BUYING", f"{tks[0]}?!" if tks else "WHAT THEY BOUGHT",
              "BOTH PARTIES BOUGHT THIS" if any(r["bipartisan"] for r in top) else "45 DAYS LATE"]
    if ovl:
        thumbs.insert(0, f"ON THE {ovl[1]['committees'][0].upper()} COMMITTEE")

    desc = [f"Every stock Congress disclosed buying in the week ending {week}, plus sector "
            "rotation, market sentiment and what to watch next.", "",
            "Chapters:", "0:00 Hook", "0:20 What Congress disclosed", "2:30 Sector moves",
            "4:00 Market mood & macro", "5:30 What to watch next", "7:00 Outro", "",
            "Sources: U.S. House Clerk financial disclosures, Senate eFD, "
            "unitedstates.github.io/congress-legislators (committee membership), SEC EDGAR, "
            "Federal Reserve (FRED), Yahoo Finance.", "",
            f"Disclaimer: {DISCLAIMER}", "",
            "I [do / do not] own any of the stocks mentioned. (Edit before publishing.)", "",
            "#stocks #congress #stockmarket " + " ".join(f"#{t}" for t in tks)]

    return "\n".join(["# Titles, thumbnail text and description", "", "## Title ideas", ""]
                     + [f"{i}. {t}" for i, t in enumerate(titles, 1)]
                     + ["", "## Thumbnail text (3–4 words)", ""] + [f"- {t}" for t in thumbs]
                     + ["", "## Description", "", "```"] + desc + ["```", ""])


def _fmt_day(iso: str) -> str:
    d = _parse_date(iso)
    return f"{d.strftime('%b')} {d.day}, {d.year}" if d else str(iso)


# ── Charts ─────────────────────────────────────────────────────────────────────

_BG, _FG, _MUTED, _GRID = "#0f1117", "#f2f2f2", "#9aa0aa", "#262a33"
_UP, _DOWN, _ACCENT = "#2fbf71", "#e5484d", "#4c8dff"
_PARTY_COL = {"D": "#3b82f6", "R": "#ef4444", "I": "#a855f7"}

FORMATS = {"16x9": (19.2, 10.8), "9x16": (10.8, 19.2)}


def _fig(fmt: str):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig = plt.figure(figsize=FORMATS[fmt], dpi=100, facecolor=_BG)
    return plt, fig


def _style_ax(ax, fs):
    ax.set_facecolor(_BG)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(_GRID)
    ax.tick_params(colors=_MUTED, labelsize=fs)
    ax.xaxis.grid(True, color=_GRID, linewidth=1)
    ax.set_axisbelow(True)


def _esc(text: str) -> str:
    """Stop matplotlib treating '$…$' as math text."""
    return text.replace("$", r"\$")


def _header(fig, title, subtitle, fmt, source):
    big = fmt == "9x16"
    fig.text(0.06, 0.955 if big else 0.92, _esc(title), color=_FG, fontsize=46 if big else 44,
             fontweight="bold", ha="left", va="top")
    fig.text(0.06, 0.905 if big else 0.845, _esc(subtitle), color=_MUTED, fontsize=26 if big else 24,
             ha="left", va="top", wrap=True)
    fig.text(0.06, 0.03, f"Source: {source} · Educational only, not financial advice",
             color=_MUTED, fontsize=16 if big else 15, ha="left")


def chart_congress_buys(data: dict, fmt: str, path: str, progress: float = 1.0) -> bool:
    """progress < 1 draws a partial reveal, for the animated renderer."""
    rows = data["congress"]["top_buys"][:8]
    if not rows:
        return False
    plt, fig = _fig(fmt)
    big = fmt == "9x16"
    ax = fig.add_axes([0.2, 0.12, 0.72, 0.72] if big else [0.14, 0.12, 0.8, 0.66])
    _style_ax(ax, 26 if big else 22)
    rows = list(reversed(rows))
    labels = [r["ticker"] for r in rows]
    vals = [r["politician_count"] for r in rows]
    cols = [("#a78bfa" if r["bipartisan"] else _PARTY_COL.get(r["parties"][0], _ACCENT) if r["parties"] else _ACCENT)
            for r in rows]
    bars = ax.barh(labels, [v * progress for v in vals], color=cols, height=0.62)
    label_alpha = max(0.0, min(1.0, (progress - 0.55) / 0.45))
    ax.tick_params(axis="y", labelsize=30 if big else 26, labelcolor=_FG, length=0)
    ax.xaxis.get_major_locator().set_params(integer=True)
    for bar, r in zip(bars, rows):
        if label_alpha > 0:
            ax.text(bar.get_width() + max(vals) * 0.02, bar.get_y() + bar.get_height() / 2,
                    _esc(f"{_money(r['amount_low'])}–{_money(r['amount_high'])}"),
                    color=_MUTED, va="center", fontsize=22 if big else 20, alpha=label_alpha)
    ax.set_xlim(0, max(vals) * 1.35)
    ax.set_xlabel("Politicians buying", color=_MUTED, fontsize=22 if big else 20)
    c = data["congress"]
    _header(fig, "What Congress bought", f"Disclosed {_fmt_day(c['window_start'])} – {_fmt_day(c['window_end'])}"
            "  ·  blue D · red R · purple both", fmt,
            "House Clerk & Senate eFD disclosures")
    fig.savefig(path, facecolor=_BG)
    plt.close(fig)
    return True


def chart_sectors(data: dict, fmt: str, path: str, progress: float = 1.0) -> bool:
    rows = data["sectors"]["all"]
    if not rows:
        return False
    plt, fig = _fig(fmt)
    big = fmt == "9x16"
    ax = fig.add_axes([0.42, 0.12, 0.5, 0.72] if big else [0.28, 0.12, 0.66, 0.66])
    _style_ax(ax, 24 if big else 20)
    rows = list(reversed(rows))
    vals = [r["ret_5d"] for r in rows]
    bars = ax.barh([r["sector"] for r in rows], [v * progress for v in vals],
                   color=[_UP if v >= 0 else _DOWN for v in vals], height=0.62)
    label_alpha = max(0.0, min(1.0, (progress - 0.55) / 0.45))
    ax.tick_params(axis="y", labelsize=24 if big else 22, labelcolor=_FG, length=0)
    ax.axvline(0, color=_MUTED, linewidth=1.5)
    span = max(abs(v) for v in vals) or 1
    ax.set_xlim(-span * 1.45, span * 1.45)
    for bar, v in zip(bars, vals):
        x = bar.get_width()
        if label_alpha > 0:
            ax.text(x + (span * 0.04 if v >= 0 else -span * 0.04),
                    bar.get_y() + bar.get_height() / 2,
                    _pct(v), color=_FG, va="center", ha="left" if v >= 0 else "right",
                    fontsize=22 if big else 20, alpha=label_alpha)
    ax.xaxis.set_major_formatter(lambda x, _: f"{x:+.0f}%" if x else "0%")
    _header(fig, "Sector moves this week", "5-day return of SPDR sector ETFs", fmt, "Yahoo Finance")
    fig.savefig(path, facecolor=_BG)
    plt.close(fig)
    return True


def chart_fear_greed(data: dict, fmt: str, path: str, progress: float = 1.0) -> bool:
    sent = data["sentiment"]
    if sent.get("score") is None:
        return False
    import math
    plt, fig = _fig(fmt)
    big = fmt == "9x16"
    ax = fig.add_axes([0.08, 0.3, 0.84, 0.45] if big else [0.2, 0.1, 0.6, 0.72])
    ax.set_aspect("equal")
    ax.axis("off")
    bands = [(0, 25, "#e5484d"), (25, 45, "#f5a524"), (45, 55, "#9aa0aa"), (55, 75, "#84cc16"), (75, 100, "#2fbf71")]
    from matplotlib.patches import Wedge
    for lo, hi, col in bands:
        ax.add_patch(Wedge((0, 0), 1.0, 180 - hi * 1.8, 180 - lo * 1.8, width=0.28, facecolor=col, edgecolor=_BG, linewidth=3))
    shown = sent["score"] * progress          # needle sweeps up from Fear
    ang = math.radians(180 - shown * 1.8)
    ax.plot([0, 0.78 * math.cos(ang)], [0, 0.78 * math.sin(ang)], color=_FG, linewidth=8, solid_capstyle="round")
    ax.add_patch(plt.Circle((0, 0), 0.06, color=_FG))
    ax.text(0, -0.27, f"{shown:.0f}", color=_FG, fontsize=110 if big else 96, ha="center", va="center", fontweight="bold")
    ax.text(0, -0.53, sent["label"] or "", color=_MUTED, fontsize=44 if big else 38, ha="center", va="center")
    ax.text(-1.0, -0.08, "Fear", color=_MUTED, fontsize=28, ha="center")
    ax.text(1.0, -0.08, "Greed", color=_MUTED, fontsize=28, ha="center")
    ax.set_xlim(-1.15, 1.15)
    ax.set_ylim(-0.66, 1.08)
    _header(fig, "Market mood", "PolitiQuant Fear & Greed composite (0–100)", fmt,
            "Yahoo Finance (VIX, SPY, RSP, HYG, LQD, TLT)")
    if big and sent["signals"]:
        y = 0.25
        for sgl in sent["signals"]:
            fig.text(0.08, y, f"{sgl['name']}", color=_FG, fontsize=26, ha="left")
            fig.text(0.92, y, f"{sgl['score']:.0f}", color=_MUTED, fontsize=26, ha="right")
            y -= 0.035
    fig.savefig(path, facecolor=_BG)
    plt.close(fig)
    return True


CHARTS = {
    "01_congress_buys": chart_congress_buys,
    "02_sectors": chart_sectors,
    "03_fear_greed": chart_fear_greed,
}


# ── Kit writer ─────────────────────────────────────────────────────────────────

def build_kit(data: dict, out_root: str = KITS_DIR, channel_name: str = "", progress=None) -> dict:
    """Write every file for `data` and zip it. Returns paths for the UI."""
    kit_dir = os.path.join(out_root, data["as_of"])
    if os.path.isdir(kit_dir):
        shutil.rmtree(kit_dir)
    os.makedirs(kit_dir)

    texts = {
        "script.md": build_script(data, channel_name),
        "shorts.md": build_shorts(data),
        "titles.md": build_titles(data),
    }
    for name, body in texts.items():
        with open(os.path.join(kit_dir, name), "w", encoding="utf-8") as f:
            f.write(body)
    with open(os.path.join(kit_dir, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)

    charts = {}
    for fmt in FORMATS:
        fdir = os.path.join(kit_dir, "charts", fmt)
        os.makedirs(fdir, exist_ok=True)
        for name, fn in CHARTS.items():
            if progress:
                progress(f"Chart {name} ({fmt})")
            path = os.path.join(fdir, f"{name}.png")
            try:
                if fn(data, fmt, path):
                    charts.setdefault(fmt, []).append(path)
            except Exception as e:
                data.setdefault("errors", {})[f"chart {name} {fmt}"] = str(e)

    zip_path = shutil.make_archive(kit_dir, "zip", root_dir=out_root, base_dir=data["as_of"])
    return {"dir": kit_dir, "zip": zip_path, "texts": texts, "charts": charts}
