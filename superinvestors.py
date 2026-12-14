"""
Superinvestor 13F tracker — who added to a stock, and by how much.

Why not scrape Dataroma: their site is an aggregation of SEC 13F filings, and
that aggregation is their product. The underlying filings are public domain and
SEC serves them to automated clients that declare a User-Agent and stay under
10 requests/second. So we go to the source: same data, no terms problem, and we
control which funds we follow.

What this gives that the existing institutional_trades.py does not: that module
returns a stock's *top holders*, which is mostly index funds (Vanguard,
BlackRock) and says nothing. This follows named managers whose decisions are
actually discretionary, and diffs quarter over quarter to show conviction.

    from superinvestors import quarter_changes, most_bought
    changes = quarter_changes("berkshire")      # new / added / reduced / exited
    rows    = most_bought()                     # across every tracked fund

⚠️ 13F timing: filings are due 45 days after quarter end, so a position shown
here may be up to four and a half months old, and the fund may already have
sold. Never present it as a live signal. `DISCLOSURE_CAVEAT` carries this.
"""

from __future__ import annotations

import difflib
import json
import re
import threading
import urllib.request
from datetime import date, datetime

import cache_db as _cdb

_HEADERS = {"User-Agent": "PolitiQuant research@politiquant.local"}
_NAMESPACE = "superinvestors"
_TTL_DAYS = 7              # 13F data changes quarterly; a week is plenty
_RATE_LOCK = threading.Lock()

DISCLOSURE_CAVEAT = (
    "13F filings are due 45 days after the quarter ends, so these positions can be "
    "up to four months old and the fund may already have changed them. They show "
    "what a manager owned on a past date, not what they are doing now."
)

# Managers worth following: discretionary, concentrated, well known enough that
# a viewer recognises the name. Index giants are deliberately absent.
FUNDS: dict[str, dict] = {
    "berkshire":    {"cik": "0001067983", "name": "Berkshire Hathaway", "manager": "Warren Buffett"},
    "scion":        {"cik": "0001649339", "name": "Scion Asset Management", "manager": "Michael Burry"},
    "pershing":     {"cik": "0001336528", "name": "Pershing Square", "manager": "Bill Ackman"},
    "appaloosa":    {"cik": "0001656456", "name": "Appaloosa", "manager": "David Tepper"},
    "duquesne":     {"cik": "0001536411", "name": "Duquesne Family Office", "manager": "Stanley Druckenmiller"},
    "baupost":      {"cik": "0001061768", "name": "Baupost Group", "manager": "Seth Klarman"},
    "bridgewater":  {"cik": "0001350694", "name": "Bridgewater Associates", "manager": "Ray Dalio"},
    "thirdpoint":   {"cik": "0001040273", "name": "Third Point", "manager": "Dan Loeb"},
    "greenlight":   {"cik": "0001079114", "name": "Greenlight Capital", "manager": "David Einhorn"},
    "tigerglobal":  {"cik": "0001167483", "name": "Tiger Global", "manager": "Chase Coleman"},
}


# ── HTTP ──────────────────────────────────────────────────────────────────────

def _get(url: str, timeout: int = 25) -> bytes:
    with _RATE_LOCK:        # SEC asks for <10 req/s; one at a time is well inside
        req = urllib.request.Request(url, headers=_HEADERS)
        return urllib.request.urlopen(req, timeout=timeout).read()


def _get_json(url: str) -> dict:
    return json.loads(_get(url))


# ── Issuer name → ticker ──────────────────────────────────────────────────────
# 13F reports CUSIPs, and no free CUSIP→ticker table exists. SEC publishes
# company names and tickers, so we match on the name — but 13F uses heavy
# abbreviations ("BANK OF AMER CORP"), hence the expansion table below.

_ABBREV = {
    "AMER": "AMERICA", "AMERN": "AMERICAN", "PETE": "PETROLEUM", "INTL": "INTERNATIONAL",
    "NATL": "NATIONAL", "FINL": "FINANCIAL", "TECH": "TECHNOLOGY", "SVCS": "SERVICES",
    "SYS": "SYSTEMS", "COMMUN": "COMMUNICATIONS", "PHARMACEUTICALS": "PHARMACEUTICAL",
    "INDS": "INDUSTRIES", "MTR": "MOTOR", "ELEC": "ELECTRIC", "RLTY": "REALTY",
    "PPTYS": "PROPERTIES", "RES": "RESOURCES", "ENTMT": "ENTERTAINMENT",
    "MGMT": "MANAGEMENT", "BK": "BANK", "STS": "STATES", "GEN": "GENERAL",
    "PAC": "PACIFIC", "ATL": "ATLANTIC", "STHN": "SOUTHERN", "NTHN": "NORTHERN",
    "MFG": "MANUFACTURING", "LABS": "LABORATORIES", "DEV": "DEVELOPMENT",
}
_DROP = re.compile(
    r"\b(INC|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|PLC|LLC|LP|HLDG|HLDGS|HOLDING|"
    r"HOLDINGS|GROUP|THE|CL|CLASS|COM|NEW|SA|NV|AG|TRUST|ADR|SHS|ORD)\b")
_SLASH = re.compile(r"/[A-Z]{2,}/?")


def _normalise(name: str) -> str:
    n = _SLASH.sub(" ", (name or "").upper())
    n = re.sub(r"[^A-Z0-9 ]", " ", n)
    words = [_ABBREV.get(w, w) for w in n.split()]
    n = _DROP.sub(" ", " ".join(words))
    n = re.sub(r"\s+", " ", n).strip()
    # Share-class markers leave a stray letter behind ("ALPHABET INC CL C"
    # -> "ALPHABET C"), which stops the name matching SEC's "ALPHABET".
    while True:
        parts = n.split()
        if len(parts) > 1 and len(parts[-1]) == 1:
            n = " ".join(parts[:-1])
            continue
        break
    return n


def _ticker_index() -> dict:
    """{normalised company name: ticker} from SEC's own ticker file."""
    cached = _cdb.get(_NAMESPACE, "ticker_index")
    if cached and cached.get("date") == date.today().isoformat():
        return cached["map"]
    try:
        raw = _get_json("https://www.sec.gov/files/company_tickers.json")
    except Exception:
        return (cached or {}).get("map", {})
    out: dict[str, str] = {}
    for v in raw.values():
        key = _normalise(v.get("title", ""))
        if key and key not in out:
            out[key] = v.get("ticker", "").upper()
    _cdb.set(_NAMESPACE, "ticker_index", {"date": date.today().isoformat(), "map": out})
    return out


def _token_index(index: dict) -> dict:
    """{frozenset of words: ticker} — order-independent lookup."""
    cached = getattr(_token_index, "_cache", None)
    if cached is not None and cached[0] is index:
        return cached[1]
    out: dict = {}
    for name, ticker in index.items():
        out.setdefault(frozenset(name.split()), ticker)
    _token_index._cache = (index, out)
    return out


def resolve_ticker(issuer: str, index: dict = None) -> "str | None":
    """
    Best-effort ticker for a 13F issuer name. None when unsure — a wrong ticker
    on screen is far worse than a missing one, so every rule here demands a
    unique winner rather than the closest guess.
    """
    index = index if index is not None else _ticker_index()
    if not index:
        return None
    key = _normalise(issuer)
    if not key:
        return None
    if key in index:
        return index[key]

    # Word order differs between filings and SEC's own file
    # ("D R HORTON" vs "HORTON D R"), so compare word sets.
    words = frozenset(key.split())
    tokens = _token_index(index)
    if words in tokens:
        return tokens[words]

    # Strong overlap, but only when exactly one candidate qualifies.
    best, best_score = None, 0.0
    for cand_words, ticker in tokens.items():
        if not cand_words:
            continue
        overlap = len(words & cand_words) / len(words | cand_words)
        if overlap > best_score:
            best, best_score = ticker, overlap
        elif overlap == best_score:
            best = None                     # tie → ambiguous, refuse
    if best and best_score >= 0.75:
        return best

    match = difflib.get_close_matches(key, index.keys(), n=1, cutoff=0.92)
    return index[match[0]] if match else None


# ── Filings ───────────────────────────────────────────────────────────────────

_NS = "{http://www.sec.gov/edgar/document/thirteenf/informationtable}"


def list_filings(fund_key: str, limit: int = 6) -> list[dict]:
    """Most recent 13F-HR filings for a fund: [{accession, filed, period}]."""
    fund = FUNDS.get(fund_key)
    if not fund:
        return []
    cik = fund["cik"]
    cache_key = f"filings:{fund_key}"
    cached = _cdb.get(_NAMESPACE, cache_key)
    if cached and _fresh(cached.get("fetched")):
        return cached["filings"][:limit]
    try:
        data = _get_json(f"https://data.sec.gov/submissions/CIK{cik}.json")
    except Exception:
        return (cached or {}).get("filings", [])[:limit]
    recent = data.get("filings", {}).get("recent", {})
    out = []
    for i, form in enumerate(recent.get("form", [])):
        if form != "13F-HR":
            continue
        out.append({"accession": recent["accessionNumber"][i],
                    "filed": recent["filingDate"][i],
                    "period": recent["reportDate"][i]})
        if len(out) >= 12:
            break
    _cdb.set(_NAMESPACE, cache_key, {"fetched": datetime.utcnow().isoformat(), "filings": out})
    return out[:limit]


def _fresh(stamp: str) -> bool:
    try:
        return (datetime.utcnow() - datetime.fromisoformat(stamp)).days < _TTL_DAYS
    except Exception:
        return False


def fetch_holdings(fund_key: str, accession: str) -> list[dict]:
    """
    One filing's holdings: [{ticker, issuer, cusip, value, shares}].

    A fund files one row per internal manager, so rows are aggregated by CUSIP —
    otherwise a single position looks like several smaller ones.
    """
    cache_key = f"holdings:{accession}"
    cached = _cdb.get(_NAMESPACE, cache_key)
    if cached:
        return cached["holdings"]

    cik = FUNDS[fund_key]["cik"].lstrip("0")
    acc = accession.replace("-", "")
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}"
    try:
        index = _get_json(f"{base}/index.json")
        names = [i["name"] for i in index["directory"]["item"]]
        table = next((n for n in names
                      if n.endswith(".xml") and n != "primary_doc.xml"), None)
        if not table:
            return []
        xml = _get(f"{base}/{table}").decode("utf-8", "ignore")
    except Exception:
        return []

    import defusedxml.ElementTree as ET
    try:
        root = ET.fromstring(xml)
    except Exception:
        return []

    agg: dict[str, dict] = {}
    for it in root.findall(f"{_NS}infoTable"):
        cusip = (it.findtext(f"{_NS}cusip") or "").strip()
        if not cusip:
            continue
        row = agg.setdefault(cusip, {"cusip": cusip, "value": 0, "shares": 0,
                                     "issuer": it.findtext(f"{_NS}nameOfIssuer") or ""})
        try:
            row["value"] += int(float(it.findtext(f"{_NS}value") or 0))
            row["shares"] += int(float(it.findtext(f"{_NS}shrsOrPrnAmt/{_NS}sshPrnamt") or 0))
        except (TypeError, ValueError):
            continue

    idx = _ticker_index()
    holdings = []
    for row in agg.values():
        row["ticker"] = resolve_ticker(row["issuer"], idx)
        holdings.append(row)
    holdings.sort(key=lambda r: r["value"], reverse=True)
    _cdb.set(_NAMESPACE, cache_key, {"holdings": holdings})
    return holdings


# ── Quarter over quarter ──────────────────────────────────────────────────────

def diff_holdings(current: list[dict], previous: list[dict]) -> dict:
    """
    What changed between two filings, keyed by CUSIP.

    Returns {"new": [...], "added": [...], "reduced": [...], "exited": [...]},
    each row carrying share counts and the percentage change.
    """
    prev = {r["cusip"]: r for r in previous}
    cur = {r["cusip"]: r for r in current}
    out = {"new": [], "added": [], "reduced": [], "exited": []}

    for cusip, row in cur.items():
        before = prev.get(cusip)
        if not before:
            out["new"].append({**row, "shares_before": 0, "pct_change": None})
            continue
        delta = row["shares"] - before["shares"]
        if delta == 0:
            continue
        pct = (delta / before["shares"] * 100) if before["shares"] else None
        entry = {**row, "shares_before": before["shares"], "shares_delta": delta,
                 "pct_change": round(pct, 1) if pct is not None else None}
        out["added" if delta > 0 else "reduced"].append(entry)

    for cusip, row in prev.items():
        if cusip not in cur:
            out["exited"].append({**row, "shares_after": 0, "pct_change": -100.0})

    for key in out:
        out[key].sort(key=lambda r: r["value"], reverse=True)
    return out


def quarter_changes(fund_key: str) -> dict:
    """Latest filing vs the one before it, with both periods labelled."""
    filings = list_filings(fund_key, limit=2)
    if len(filings) < 2:
        return {"fund": fund_key, "error": "need two filings to compare"}
    cur_f, prev_f = filings[0], filings[1]
    current = fetch_holdings(fund_key, cur_f["accession"])
    previous = fetch_holdings(fund_key, prev_f["accession"])
    if not current:
        return {"fund": fund_key, "error": "could not read the latest filing"}
    changes = diff_holdings(current, previous)
    return {
        "fund": fund_key,
        "name": FUNDS[fund_key]["name"],
        "manager": FUNDS[fund_key]["manager"],
        "period": cur_f["period"],
        "filed": cur_f["filed"],
        "compared_to": prev_f["period"],
        "holdings": current,
        "portfolio_value": sum(r["value"] for r in current),
        "changes": changes,
        "caveat": DISCLOSURE_CAVEAT,
    }


# Funds hold ETFs and trusts too; naming those as "what Burry is buying" is
# noise, and iShares/SPDR products dominate the raw counts.
_FUND_PRODUCT = re.compile(
    r"\b(ISHARES|SPDR|VANGUARD|INVESCO|PROSHARES|DIREXION|WISDOMTREE|SCHWAB STRATEGIC|"
    r"SELECT SECTOR|ETF|ETN|INDEX FD|INDEX FUND|TR UNIT|UNIT SER)\b", re.I)


def is_fund_product(issuer: str) -> bool:
    return bool(_FUND_PRODUCT.search(issuer or ""))


def most_bought(fund_keys: list = None, progress=None) -> list[dict]:
    """
    Stocks bought by the most tracked funds last quarter, strongest first.

    [{ticker, issuer, funds: [{manager, action, pct_change, value}], score}]
    """
    buys: dict[str, dict] = {}
    for key in (fund_keys or list(FUNDS)):
        if progress:
            progress(FUNDS[key]["name"])
        res = quarter_changes(key)
        if res.get("error"):
            continue
        for action in ("new", "added"):
            for row in res["changes"][action]:
                if is_fund_product(row["issuer"]):
                    continue                       # ETFs are not stock picks
                tk = row.get("ticker") or row["issuer"]
                entry = buys.setdefault(tk, {"ticker": row.get("ticker"),
                                             "issuer": row["issuer"], "funds": []})
                # One line per manager: a fund files share classes and internal
                # managers separately, which otherwise counts Buffett twice.
                existing = next((f for f in entry["funds"] if f["fund"] == res["name"]), None)
                if existing:
                    existing["value"] += row["value"]
                    if action == "new" and existing["action"] != "new":
                        existing["action"] = "new"
                    continue
                entry["funds"].append({
                    "manager": res["manager"], "fund": res["name"], "action": action,
                    "pct_change": row.get("pct_change"), "value": row["value"],
                    "period": res["period"],
                })
    rows = list(buys.values())
    for r in rows:
        # A brand new position is a stronger statement than topping one up.
        r["fund_count"] = len(r["funds"])
        r["new_positions"] = sum(1 for f in r["funds"] if f["action"] == "new")
        r["total_value"] = sum(f["value"] for f in r["funds"])
        r["score"] = r["fund_count"] * 10 + r["new_positions"] * 5
    rows.sort(key=lambda r: (r["score"], r["total_value"]), reverse=True)
    return rows


def overlap_with_congress(congress_tickers: list, fund_keys: list = None) -> list[dict]:
    """Stocks that both Congress and a tracked manager bought — the strongest hook."""
    wanted = {t.upper() for t in congress_tickers if t}
    return [r for r in most_bought(fund_keys) if (r.get("ticker") or "").upper() in wanted]
