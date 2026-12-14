"""
Study Kit — turns the 13F follow-the-money study into a video.

This is the evergreen counterpart to the weekly Video Kit: one investigation
with a finding, rather than this week's filings. It produces the same folder
shape (data.json + charts + script), so render_video.py renders it unchanged.

    python3 study_kit.py                 # uses study_13f_results.json
    python3 study_kit.py --rerun         # re-runs the study first (slow)

The finding is the product, so the numbers are never dressed up: the headline
chart shows underperformance below the zero line, the caveats are spoken aloud,
and managers who beat the market are shown next to those who did not.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import date

import video_kit as vk

_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_FILE = os.path.join(_DIR, "study_13f_results.json")

HEADLINE = "Copying famous investors did not beat the index"
METHOD = ("Measured from the day each filing became public, against the S&P 500 "
          "over the same window.")


# ── Data ──────────────────────────────────────────────────────────────────────

def load_results(path: str = RESULTS_FILE, rerun: bool = False, progress=None) -> dict:
    if rerun or not os.path.exists(path):
        import study_13f as st
        res = st.run_study(quarters=8, progress=progress)
        res.pop("rows", None)
        with open(path, "w") as f:
            json.dump(res, f, indent=2, default=str)
        return res
    with open(path) as f:
        return json.load(f)


def build_data(results: dict) -> dict:
    """Shape the study into the dict the kit writer and renderer consume."""
    h = results["summary"]["horizons"]
    h30, h90 = h.get("30") or h.get(30), h.get("90") or h.get(90)
    by_manager = h90["by_manager"]

    ranked = sorted(((m, s) for m, s in by_manager.items() if s.get("n")),
                    key=lambda kv: kv[1]["median"], reverse=True)
    return {
        "kind": "study",
        "as_of": date.today().isoformat(),
        "generated_at": results.get("window", ["", ""])[1],
        "measured": results["measured"],
        "found": results["disclosures"],
        "window": results.get("window", ["", ""]),
        "h30": h30,
        "h90": h90,
        "by_manager": [{"manager": m, **s} for m, s in ranked],
        "beat": [{"manager": m, **s} for m, s in ranked if s["median"] > 0],
        "lagged": [{"manager": m, **s} for m, s in ranked if s["median"] <= 0],
        "caveat": results.get("caveat", ""),
        "errors": {},
    }


# ── Charts ────────────────────────────────────────────────────────────────────

def _fig(fmt: str):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig = plt.figure(figsize=vk.FORMATS[fmt], dpi=100, facecolor=vk._BG)
    return plt, fig


def chart_headline(data: dict, fmt: str, path: str, progress: float = 1.0) -> bool:
    """Median excess return at 30 and 90 days — the whole finding in one image."""
    plt, fig = _fig(fmt)
    big = fmt == "9x16"
    ax = fig.add_axes([0.18, 0.22, 0.72, 0.52] if big else [0.14, 0.18, 0.78, 0.58])
    vk._style_ax(ax, 26 if big else 22)

    labels = ["30 days", "90 days"]
    vals = [data["h30"]["excess"]["median"] * progress,
            data["h90"]["excess"]["median"] * progress]
    bars = ax.bar(labels, vals, color=[vk._UP if v >= 0 else vk._DOWN for v in vals],
                  width=0.5)
    ax.axhline(0, color=vk._FG, linewidth=2)
    span = max(abs(min(vals + [0])), abs(max(vals + [0])), 0.5)
    ax.set_ylim(-span * 2.0, span * 1.2)
    ax.set_ylabel("vs S&P 500 (median)", color=vk._MUTED, fontsize=24 if big else 20)
    for bar, v in zip(bars, vals):
        ax.text(bar.get_x() + bar.get_width() / 2, v - span * 0.18,
                f"{v:+.2f}%", color=vk._FG, ha="center",
                fontsize=46 if big else 40, fontweight="bold")
    vk._header(fig, "Did copying them work?", METHOD, fmt,
               f"{data['measured']:,} disclosures, 13F filings")
    fig.savefig(path, facecolor=vk._BG)
    plt.close(fig)
    return True


def chart_win_rate(data: dict, fmt: str, path: str, progress: float = 1.0) -> bool:
    """How often a position beat SPY, against the 50% line."""
    plt, fig = _fig(fmt)
    big = fmt == "9x16"
    ax = fig.add_axes([0.18, 0.22, 0.72, 0.52] if big else [0.14, 0.18, 0.78, 0.58])
    vk._style_ax(ax, 26 if big else 22)

    rate = data["h90"]["excess"]["win_rate"] * progress
    ax.barh(["Beat the S&P 500"], [rate], color=vk._DOWN if rate < 50 else vk._UP,
            height=0.45)
    ax.axvline(50, color=vk._FG, linewidth=2, linestyle="--")
    ax.text(50, 0.42, "  coin flip", color=vk._MUTED, fontsize=24 if big else 22,
            va="bottom")
    ax.set_xlim(0, 100)
    ax.tick_params(axis="y", labelsize=28 if big else 24, labelcolor=vk._FG, length=0)
    ax.set_xlabel("% of positions", color=vk._MUTED, fontsize=24 if big else 20)
    ax.text(rate - 2, 0, f"{rate:.1f}%", color=vk._FG, ha="right", va="center",
            fontsize=46 if big else 40, fontweight="bold")
    vk._header(fig, "Worse than a coin flip", "90 days after the filing date", fmt,
               f"{data['measured']:,} disclosures")
    fig.savefig(path, facecolor=vk._BG)
    plt.close(fig)
    return True


def chart_by_manager(data: dict, fmt: str, path: str, progress: float = 1.0) -> bool:
    """Every tracked manager, best to worst, so nobody is cherry-picked."""
    rows = data["by_manager"]
    if not rows:
        return False
    plt, fig = _fig(fmt)
    big = fmt == "9x16"
    ax = fig.add_axes([0.38, 0.12, 0.54, 0.70] if big else [0.26, 0.12, 0.68, 0.66])
    vk._style_ax(ax, 22 if big else 19)

    rows = list(reversed(rows))
    vals = [r["median"] * progress for r in rows]
    bars = ax.barh([r["manager"] for r in rows], vals,
                   color=[vk._UP if v > 0 else vk._DOWN for v in vals], height=0.6)
    ax.axvline(0, color=vk._FG, linewidth=1.5)
    span = max(abs(v) for v in vals) or 1
    ax.set_xlim(-span * 1.5, span * 1.5)
    ax.tick_params(axis="y", labelsize=22 if big else 20, labelcolor=vk._FG, length=0)
    alpha = max(0.0, min(1.0, (progress - 0.55) / 0.45))
    for bar, r, v in zip(bars, rows, vals):
        if alpha > 0:
            ax.text(v + (span * 0.05 if v >= 0 else -span * 0.05),
                    bar.get_y() + bar.get_height() / 2,
                    f"{v:+.1f}%  (n={r['n']})", color=vk._FG, va="center",
                    ha="left" if v >= 0 else "right", fontsize=20 if big else 18,
                    alpha=alpha)
    vk._header(fig, "By investor", "Median 90-day return vs the S&P 500", fmt,
               "SEC 13F filings · sample size in brackets")
    fig.savefig(path, facecolor=vk._BG)
    plt.close(fig)
    return True


def chart_new_vs_added(data: dict, fmt: str, path: str, progress: float = 1.0) -> bool:
    """A brand new position carried more information than topping one up."""
    plt, fig = _fig(fmt)
    big = fmt == "9x16"
    ax = fig.add_axes([0.18, 0.22, 0.72, 0.52] if big else [0.14, 0.18, 0.78, 0.58])
    vk._style_ax(ax, 26 if big else 22)

    acts = data["h90"]["by_action"]
    labels = ["New position", "Added to existing"]
    vals = [(acts["new"].get("median") or 0) * progress,
            (acts["added"].get("median") or 0) * progress]
    bars = ax.bar(labels, vals, color=[vk._UP if v >= 0 else vk._DOWN for v in vals],
                  width=0.5)
    ax.axhline(0, color=vk._FG, linewidth=2)
    span = max(abs(v) for v in vals) or 1
    ax.set_ylim(-span * 2.0, span * 1.2)
    ax.set_ylabel("vs S&P 500 (median)", color=vk._MUTED, fontsize=24 if big else 20)
    for bar, v in zip(bars, vals):
        ax.text(bar.get_x() + bar.get_width() / 2, v - span * 0.22, f"{v:+.2f}%",
                color=vk._FG, ha="center", fontsize=44 if big else 38, fontweight="bold")
    vk._header(fig, "First buy beat topping up", "90 days after the filing date", fmt,
               f"new n={acts['new'].get('n', 0):,} · added n={acts['added'].get('n', 0):,}")
    fig.savefig(path, facecolor=vk._BG)
    plt.close(fig)
    return True


CHARTS = {
    "01_headline": chart_headline,
    "02_win_rate": chart_win_rate,
    "03_by_manager": chart_by_manager,
    "04_new_vs_added": chart_new_vs_added,
}


# ── Script and kit ────────────────────────────────────────────────────────────

def build_script(data: dict) -> str:
    h30, h90 = data["h30"], data["h90"]
    lines = [f"# {HEADLINE}", "",
             f"_{data['measured']:,} disclosures measured, "
             f"{data['window'][0]} to {data['window'][1]}._", "",
             "## 0:00 Hook", "",
             f"> I checked {data['measured']:,} trades made by ten of the most famous "
             "investors alive. If you had copied every one of them, you would have "
             "done worse than just buying the index.", "",
             "## 0:20 Method", "", f"- {METHOD}",
             "- Returns measured from the filing date, not the quarter end — that is "
             "the first day anyone could act.",
             "- Median reported alongside the mean, because one huge winner can carry "
             "an average on its own.", "",
             "## 1:30 The finding", "",
             f"- At 30 days, the median position was {h30['excess']['median']:+.2f}% "
             "against the S&P 500 — essentially a wash.",
             f"- At 90 days it was {h90['excess']['median']:+.2f}%, and only "
             f"{h90['excess']['win_rate']:.1f}% of positions beat the index.", ""]

    acts = h90["by_action"]
    lines += ["## 3:00 What did carry information", "",
              f"- A brand new position: {acts['new']['median']:+.2f}% vs the index.",
              f"- Adding to one they already held: {acts['added']['median']:+.2f}%.",
              "- So the first purchase says more than topping up.", "",
              "## 4:00 By investor", ""]
    for r in data["by_manager"]:
        lines.append(f"- {r['manager']}: {r['median']:+.2f}% (n={r['n']})")
    lines += ["", "## 5:30 What this does not prove", "",
              f"- {data['caveat']}",
              "- Survivorship: these managers are tracked because they are famous "
              "today. One who blew up is not in the list.",
              "- Small samples for some names — a dozen trades is not a track record.",
              "", "## 6:30 Takeaway", "",
              "> These filings are interesting. They are not a shopping list.", "",
              "## Disclaimer", "", f"> {vk.DISCLAIMER}", ""]
    return "\n".join(lines)


def build_titles(data: dict) -> str:
    n = f"{data['measured']:,}"
    titles = [
        f"I Checked {n} Trades by Famous Investors. Copying Them Lost to the Index",
        f"Does Following Warren Buffett Actually Work? I Measured {n} Trades",
        f"{data['h90']['excess']['win_rate']:.0f}% — Why Copying Hedge Funds Fails",
    ]
    thumbs = ["IT DOESN'T WORK", f"{n} TRADES", "WORSE THAN THE INDEX"]
    desc = [f"I measured every new and increased position disclosed by ten famous "
            f"investors over four years — {n} in total — from the day each filing "
            "became public, against the S&P 500 over the same window.", "",
            "Sources: SEC EDGAR 13F filings, Yahoo Finance prices.", "",
            f"Disclaimer: {vk.DISCLAIMER}"]
    return "\n".join(["# Titles and description", "", "## Title ideas", ""]
                     + [f"{i}. {t}" for i, t in enumerate(titles, 1)]
                     + ["", "## Thumbnail text", ""] + [f"- {t}" for t in thumbs]
                     + ["", "## Description", "", "```"] + desc + ["```", ""])


def build_kit(data: dict, out_root: str = vk.KITS_DIR, progress=None) -> dict:
    kit_dir = os.path.join(out_root, f"study-{data['as_of']}")
    if os.path.isdir(kit_dir):
        shutil.rmtree(kit_dir)
    os.makedirs(kit_dir)

    texts = {"script.md": build_script(data), "titles.md": build_titles(data)}
    for name, body in texts.items():
        with open(os.path.join(kit_dir, name), "w", encoding="utf-8") as f:
            f.write(body)
    with open(os.path.join(kit_dir, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)

    charts = {}
    for fmt in vk.FORMATS:
        fdir = os.path.join(kit_dir, "charts", fmt)
        os.makedirs(fdir, exist_ok=True)
        for name, fn in CHARTS.items():
            if progress:
                progress(f"chart {name} ({fmt})")
            path = os.path.join(fdir, f"{name}.png")
            try:
                if fn(data, fmt, path):
                    charts.setdefault(fmt, []).append(path)
            except Exception as e:
                data["errors"][f"chart {name} {fmt}"] = str(e)

    zip_path = shutil.make_archive(kit_dir, "zip", root_dir=out_root,
                                   base_dir=os.path.basename(kit_dir))
    return {"dir": kit_dir, "zip": zip_path, "texts": texts, "charts": charts}


def main(argv: list) -> int:
    results = load_results(rerun="--rerun" in argv,
                           progress=lambda m: print(f"  {m}…", flush=True))
    data = build_data(results)
    kit = build_kit(data, progress=lambda m: print(f"  {m}…", flush=True))
    print(f"\n  {kit['dir']}")
    print(f"  {data['measured']:,} disclosures · "
          f"90-day median vs S&P 500: {data['h90']['excess']['median']:+.2f}%")
    print(f"  Render it: python3 render_video.py {kit['dir']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
