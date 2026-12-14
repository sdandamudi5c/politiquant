"""
Congressional committee membership + trade/oversight overlap.

Source: https://unitedstates.github.io/congress-legislators/
        committees-current.json + committee-membership-current.json
        (public domain, no API key). Names resolve to bioguide IDs via
        legislators-current.json, already fetched by party_lookup.

Why: a trade is far more interesting when the politician sits on the committee
that oversees that industry — "Armed Services member bought a defense stock".
That is a factual overlap of two public records, NOT evidence of wrongdoing.
Never phrase it as insider trading; see OVERLAP_CAVEAT.

Cached 7 days in cache.db (membership changes rarely).
"""

from __future__ import annotations

import difflib
import re
from datetime import date, timedelta

import requests

import cache_db as _cdb
from party_lookup import _clean_name as _clean  # same normalisation as party lookup

_NAMESPACE = "committees"
_CACHE_KEY = "membership"
_TTL_DAYS = 7

_COMMITTEES_URL = "https://unitedstates.github.io/congress-legislators/committees-current.json"
_MEMBERSHIP_URL = "https://unitedstates.github.io/congress-legislators/committee-membership-current.json"
_LEGISLATORS_URL = "https://unitedstates.github.io/congress-legislators/legislators-current.json"

OVERLAP_CAVEAT = (
    "An overlap means the politician sits on a committee whose policy area covers this "
    "company's sector. It is a factual link between two public records — not evidence "
    "of insider trading or any wrongdoing."
)

# ── Committee → the yfinance sectors it plausibly oversees ─────────────────────
# Keyed by the dataset's committee id (thomas_id). Conservative on purpose:
# only sectors where the committee's jurisdiction is direct and well known.
# "short" is the on-screen label for videos.
COMMITTEE_SECTORS: dict[str, dict] = {
    # House
    "HSAG": {"short": "Agriculture",        "sectors": {"Consumer Defensive", "Basic Materials"}},
    "HSAS": {"short": "Armed Services",     "sectors": {"Industrials"}, "industries": {"aerospace", "defense"}},
    "HSBA": {"short": "Financial Services", "sectors": {"Financial Services", "Real Estate"}},
    "HSIF": {"short": "Energy & Commerce",  "sectors": {"Energy", "Utilities", "Healthcare",
                                                        "Communication Services", "Technology"}},
    "HSII": {"short": "Natural Resources",  "sectors": {"Energy", "Basic Materials"}},
    "HSPW": {"short": "Transportation",     "sectors": {"Industrials"}},
    "HSSY": {"short": "Science & Space",    "sectors": {"Technology"}, "industries": {"aerospace"}},
    # Ways & Means / Finance write tax law, which touches every sector; claiming they
    # "oversee" financials would flag almost anything. Limited to Healthcare, their
    # direct jurisdiction via Medicare/Medicaid.
    "HSWM": {"short": "Ways & Means",       "sectors": {"Healthcare"}},
    "HSHM": {"short": "Homeland Security",  "sectors": {"Industrials"}, "industries": {"security", "defense"}},
    "HLIG": {"short": "Intelligence",       "sectors": set(), "industries": {"defense", "security"}},
    # Senate
    "SSAF": {"short": "Agriculture",        "sectors": {"Consumer Defensive", "Basic Materials"}},
    "SSAS": {"short": "Armed Services",     "sectors": {"Industrials"}, "industries": {"aerospace", "defense"}},
    "SSBK": {"short": "Banking & Housing",  "sectors": {"Financial Services", "Real Estate"}},
    "SSCM": {"short": "Commerce & Science", "sectors": {"Technology", "Communication Services", "Industrials"}},
    "SSEG": {"short": "Energy",             "sectors": {"Energy", "Utilities", "Basic Materials"}},
    "SSEV": {"short": "Environment",        "sectors": {"Utilities", "Basic Materials"}},
    "SSFI": {"short": "Finance",            "sectors": {"Healthcare"}},
    "SSHR": {"short": "Health & Education", "sectors": {"Healthcare"}},
    "SLIN": {"short": "Intelligence",       "sectors": set(), "industries": {"defense", "security"}},
    "SSGA": {"short": "Homeland Security",  "sectors": {"Industrials"}, "industries": {"security", "defense"}},
}


_NAME_PREFIX = re.compile(
    r"^(?:United States\s+)?(?:House|Senate)\s+"
    r"(?:Permanent\s+)?(?:Select\s+|Special\s+)?(?:Sub)?Committee\s+(?:on\s+|of\s+)?(?:the\s+)?",
    re.I)


def _short_name(full: str) -> str:
    """'House Committee on the Judiciary' → 'Judiciary'."""
    return _NAME_PREFIX.sub("", full or "").strip() or full


# ── Cache ──────────────────────────────────────────────────────────────────────

def _load_cache() -> dict:
    return _cdb.get(_NAMESPACE, _CACHE_KEY) or {}


def _save_cache(data: dict) -> None:
    _cdb.set(_NAMESPACE, _CACHE_KEY, data)


# ── Fetch + build ──────────────────────────────────────────────────────────────

def _fetch() -> dict:
    """
    Build {bioguide: [{id, name, short, chamber, title}]} plus a name index.

    Returns a dict with keys: fetched_date, by_bioguide, name_to_bioguide, error.
    Subcommittee rows (ids like 'SSAF13') roll up to the parent committee.
    """
    out = {"fetched_date": date.today().isoformat(), "by_bioguide": {},
           "name_to_bioguide": {}, "error": None}
    try:
        committees = requests.get(_COMMITTEES_URL, timeout=20).json()
        membership = requests.get(_MEMBERSHIP_URL, timeout=20).json()
        legislators = requests.get(_LEGISLATORS_URL, timeout=20).json()
    except Exception as e:
        out["error"] = str(e)
        return out

    meta = {c.get("thomas_id"): c for c in committees if c.get("thomas_id")}

    by_bio: dict[str, list] = {}
    for cid, members in (membership or {}).items():
        parent = cid if cid in meta else cid[:4]       # 'SSAF13' → 'SSAF'
        info = meta.get(parent)
        if not info:
            continue
        cfg = COMMITTEE_SECTORS.get(parent, {})
        for m in members or []:
            bio = m.get("bioguide")
            if not bio:
                continue
            rows = by_bio.setdefault(bio, [])
            if any(r["id"] == parent for r in rows):    # already have the parent
                continue
            rows.append({
                "id": parent,
                "name": info.get("name", parent),
                "short": cfg.get("short", _short_name(info.get("name", parent))),
                "chamber": info.get("type", ""),
                "title": m.get("title", ""),            # Chairman / Ranking Member
                "oversees": bool(cfg),
            })

    names: dict[str, str] = {}
    last_names: dict[str, list] = {}
    for leg in legislators or []:
        bio = (leg.get("id") or {}).get("bioguide")
        n = leg.get("name") or {}
        if not bio:
            continue
        for key in (n.get("official_full"), f"{n.get('first', '')} {n.get('last', '')}",
                    f"{n.get('nickname', '')} {n.get('last', '')}"):
            if key and key.strip():
                names[_clean(key)] = bio
        last = _clean(n.get("last", ""))
        if last and bio not in last_names.setdefault(last, []):
            last_names[last].append(bio)

    out["by_bioguide"] = by_bio
    out["name_to_bioguide"] = names
    out["last_name_to_bioguide"] = last_names
    return out


def get_lookup(force: bool = False) -> dict:
    """Cached committee lookup; refetches after 7 days. Never raises."""
    cache = _load_cache()
    if not force and cache.get("by_bioguide"):
        try:
            fetched = date.fromisoformat(cache.get("fetched_date", ""))
            if date.today() - fetched < timedelta(days=_TTL_DAYS):
                return cache
        except Exception:
            pass
    fresh = _fetch()
    if fresh.get("by_bioguide"):
        _save_cache(fresh)
        return fresh
    if cache.get("by_bioguide"):            # keep serving stale data on fetch failure
        cache["stale"] = True
        return cache
    return fresh


_SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "mr", "mrs", "ms", "dr", "hon"}


def _name_keys(name: str) -> str:
    """Normalise a PTR name: drop honorifics/suffixes so 'John J Mr McGuire' matches."""
    cleaned = _clean(name or "")
    parts = [p for p in cleaned.replace(".", " ").split() if p not in _SUFFIXES]
    return " ".join(parts)


def get_committees(name: str, lookup: dict = None) -> list[dict]:
    """
    Committees for a politician name (PTR spelling). [] when unknown.
    Matching mirrors party_lookup: exact, then fuzzy, then first+last.
    """
    if not name:
        return []
    lookup = lookup or get_lookup()
    names = lookup.get("name_to_bioguide", {})
    by_bio = lookup.get("by_bioguide", {})
    if not names:
        return []

    key = _name_keys(name)
    bio = names.get(key)
    if not bio:
        close = difflib.get_close_matches(key, names.keys(), n=1, cutoff=0.86)
        if close:
            bio = names[close[0]]
    parts = key.split()
    if not bio and len(parts) >= 2:          # 'maria elvira salazar' → 'maria salazar'
        cand = f"{parts[0]} {parts[-1]}"
        bio = names.get(cand)
        if not bio:
            close = difflib.get_close_matches(cand, names.keys(), n=1, cutoff=0.9)
            if close:
                bio = names[close[0]]
    if not bio and parts:
        # Last resort: unique last name ('Thomas H Tuberville' → 'Tommy Tuberville').
        # Only when exactly one sitting member has it, so we never guess between two.
        matches = lookup.get("last_name_to_bioguide", {}).get(parts[-1], [])
        if len(matches) == 1:
            bio = matches[0]
    return by_bio.get(bio, []) if bio else []


def committee_labels(name: str, lookup: dict = None, only_oversight: bool = False) -> list[str]:
    """Short committee labels for display, e.g. ['Armed Services', 'Ways & Means']."""
    rows = get_committees(name, lookup)
    if only_oversight:
        rows = [r for r in rows if r["oversees"]]
    return [r["short"] for r in rows]


# ── Overlap: does a member's committee cover this stock's sector? ──────────────

def find_overlap(name: str, sector: str = None, industry: str = None,
                 lookup: dict = None) -> list[dict]:
    """
    Committees of `name` whose jurisdiction covers this stock's sector/industry.

    Returns [{id, short, name, title, matched_on}], empty when there is no
    overlap or the sector is unknown. matched_on is "sector" or "industry".
    """
    if not (sector or industry):
        return []
    sector = (sector or "").strip()
    ind = (industry or "").lower()
    hits = []
    for row in get_committees(name, lookup):
        cfg = COMMITTEE_SECTORS.get(row["id"])
        if not cfg:
            continue
        if sector and sector in cfg.get("sectors", set()):
            hits.append({**row, "matched_on": "sector"})
        elif ind and any(k in ind for k in cfg.get("industries", set())):
            hits.append({**row, "matched_on": "industry"})
    return hits


def overlap_sentence(name: str, ticker: str, overlaps: list[dict]) -> str:
    """One neutral, publishable sentence describing an overlap."""
    if not overlaps:
        return ""
    labels = " and ".join(sorted({o["short"] for o in overlaps}))
    role = next((o["title"] for o in overlaps if o.get("title")), "")
    seat = f" ({role})" if role else ""
    return (f"{name} sits on the {labels} committee{'s' if ' and ' in labels else ''}{seat}, "
            f"whose policy area covers {ticker}'s sector.")
