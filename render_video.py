"""
PolitiQuant · Video renderer — turns a Video Kit into a finished MP4.

Zero manual steps: narration is written from the kit's own data, spoken by the
macOS `say` voice, laid over slides rendered here, and muxed by ffmpeg.

    python3 render_video.py                     # newest kit
    python3 render_video.py video_kits/2026-12-12
    python3 render_video.py --voice Samantha --shorts

Needs only what the Mac already has: `say` (built in) and ffmpeg.

Deliberate choices
------------------
* Narration is generated from `data.json`, NOT read from script.md. The script
  carries creator notes ("Say on screen:", "[$___]") that must never be spoken.
* Every slide's text is drawn into the image. This ffmpeg build has no libass
  or freetype filters, so burned-in captions are not available.
* The published-wording rules from video_kit.py apply here too: no BUY/SELL
  labels, no ML predictions, the 45-day delay stated, the disclaimer read aloud,
  and any committee overlap paired with its caveat.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

import video_kit as vk
from committees import OVERLAP_CAVEAT

W, H = 1920, 1080
SHORT_W, SHORT_H = 1080, 1920
DEFAULT_VOICE = "Samantha"
GAP_SECONDS = 0.35          # breath between segments


# ── Narration ─────────────────────────────────────────────────────────────────

def _spoken_money(n: float) -> str:
    """'$17K' reads badly; say it as words."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} million dollars".replace(".0 ", " ")
    if n >= 1_000:
        return f"{round(n / 1_000):,} thousand dollars"
    return f"{n:,.0f} dollars"


def build_narration(data: dict) -> list[dict]:
    """
    [{"text": spoken words, "slide": {...}}] — the whole video, in order.

    Written for the ear: no markdown, no brackets, no stage directions.
    Dispatches on the kit type: the weekly roundup and the 13F study are
    different programmes and share nothing but the disclaimer.
    """
    if data.get("kind") == "study":
        return build_study_narration(data)

    c = data["congress"]
    s = data["sectors"]
    sent = data["sentiment"]
    focus = data.get("focus")
    top = c["top_buys"]
    segs: list[dict] = []

    week = f"{vk._fmt_day(c['window_start'])} to {vk._fmt_day(c['window_end'])}"
    overlap_row = next((r for r in top if r.get("overlaps")), None)

    # 1. Hook — the committee question is the premise of the channel, so it leads
    #    whether or not an overlap turned up this week.
    if overlap_row:
        o = overlap_row["overlaps"][0]
        segs.append({
            "text": (f"A member of the {o['committees'][0]} committee just disclosed buying "
                     f"{_say_ticker(overlap_row['ticker'])} — a company their own committee "
                     "oversees. Every week I check the same thing: do the politicians buying "
                     "a stock sit on the committee that regulates it?"),
            "slide": {"type": "title", "title": f"{o['committees'][0]} Committee",
                      "subtitle": f"bought {overlap_row['ticker']} · {week}",
                      "big": overlap_row["ticker"]}})
    elif top:
        row = next((r for r in top if r["ticker"] == focus["ticker"]), top[0]) if focus else top[0]
        segs.append({
            "text": (f"Every week I check one thing: do the politicians buying a stock sit on "
                     f"the committee that regulates it? This week, {c['unique_politicians']} "
                     f"politicians disclosed trades, and the most bought was "
                     f"{_say_ticker(row['ticker'])}. Here is who they are, and what they oversee."),
            "slide": {"type": "title", "title": "Who Oversees What They Bought",
                      "subtitle": week, "big": row["ticker"]}})
    else:
        segs.append({"text": "Congress was quiet this week, but the market was not. "
                             "Here is what moved.",
                     "slide": {"type": "title", "title": "Markets This Week",
                               "subtitle": week, "big": ""}})

    # 2. Week in numbers
    segs.append({
        "text": (f"This week, {c['unique_politicians']} politicians filed "
                 f"{c['filings']} trades: {c['buy_trades']} purchases and {c['sell_trades']} sales."),
        "slide": {"type": "chart", "name": "01_congress_buys",
                  "caption": f"{c['filings']} filings · {c['unique_politicians']} politicians"}})

    # 3. The top buys, one slide each
    for row in top[:3]:
        who = (f"{row['politician_count']} politicians"
               if row["politician_count"] > 1 else row["politicians"][0])
        parties = " from both parties" if row["bipartisan"] else ""
        seats = [f"{name} sits on {labels[0]}"
                 for name, labels in list((row.get("committees") or {}).items())[:2]]
        text = f"{_say_ticker(row['ticker'])}."
        if seats:
            text += " " + ". ".join(seats) + "."
        text += (f" {who}{parties} disclosed "
                 f"{row['trade_count']} purchase{'s' if row['trade_count'] > 1 else ''}, "
                 f"worth between {_spoken_money(row['amount_low'])} and "
                 f"{_spoken_money(row['amount_high'])}.")
        sm = row.get("smart_money") or []
        if sm:
            names = ", ".join(f["manager"] for f in sm[:3])
            text += (f" And it is not just Congress: {names} also bought it, "
                     "according to the latest quarterly fund filings.")
        segs.append({"text": text,
                     "slide": {"type": "stock", "ticker": row["ticker"],
                               "name": row.get("asset_name", ""),
                               "lines": _stock_slide_lines(row)}})

    # 4. Committee overlap + its caveat (never one without the other)
    if overlap_row:
        o = overlap_row["overlaps"][0]
        segs.append({"text": o["sentence"] + " " + OVERLAP_CAVEAT,
                     "slide": {"type": "text", "heading": "Committee overlap",
                               "body": o["sentence"],
                               "footer": "A link between two public records — not evidence "
                                         "of wrongdoing."}})

    # 5. The 45-day caveat, always
    lag = c.get("median_disclosure_lag_days")
    lag_txt = (f" This week the typical gap was {lag} days."
               if lag is not None else "")
    segs.append({"text": "One thing to keep in mind: members of Congress have up to 45 days to "
                         "report a trade." + lag_txt + " These are not real time moves.",
                 "slide": {"type": "text", "heading": "Reported up to 45 days late",
                           "body": (f"Typical gap this week: {lag} days" if lag is not None
                                    else "Filings lag the trade"),
                           "footer": "Public disclosures, not live signals."}})

    # 6. Sectors
    if s.get("all"):
        up, total = s.get("up_count", 0), len(s["all"])
        if s["leaders"]:
            lead = s["leaders"][0]
            text = (f"{up} of {total} sectors rose this week, led by {lead['sector']}, "
                    f"up {abs(lead['ret_5d']):.1f} percent.")
        else:
            text = f"A tough week: all {total} sectors fell."
        if s["laggards"]:
            lag_s = s["laggards"][0]
            text += f" The biggest drop was {lag_s['sector']}, down {abs(lag_s['ret_5d']):.1f} percent."
        segs.append({"text": text,
                     "slide": {"type": "chart", "name": "02_sectors",
                               "caption": "5-day sector returns"}})

    # 7. Market mood
    if sent.get("score") is not None:
        segs.append({
            "text": (f"Our market mood gauge reads {sent['score']:.0f} out of 100, which is "
                     f"{sent['label']}. It combines volatility, momentum, market breadth, "
                     "junk bond demand and safe haven flows."),
            "slide": {"type": "chart", "name": "03_fear_greed",
                      "caption": f"{sent['score']:.0f} / 100 — {sent['label']}"}})

    # 8. What to watch
    earnings = data.get("earnings_next_60d") or {}
    if earnings:
        items = sorted(earnings.items(), key=lambda kv: kv[1])[:4]
        spoken = ", ".join(f"{_say_ticker(t)} on {vk._fmt_day(d)}" for t, d in items)
        segs.append({"text": f"Coming up, earnings for stocks Congress bought: {spoken}.",
                     "slide": {"type": "text", "heading": "Earnings ahead",
                               "body": "\n".join(f"{t} — {vk._fmt_day(d)}" for t, d in items),
                               "footer": "Dates from Yahoo Finance"}})

    # 9. Disclaimer + call to action
    segs.append({"text": vk.DISCLAIMER + " If this was useful, subscribe for a new breakdown "
                                         "every week.",
                 "slide": {"type": "text", "heading": "Not financial advice",
                           "body": "Educational only. Do your own research.",
                           "footer": "New breakdown every week"}})
    return segs


def build_study_narration(data: dict) -> list[dict]:
    """Narration for the 13F follow-the-money study (study_kit.py)."""
    h30, h90 = data["h30"], data["h90"]
    n = f"{data['measured']:,}"
    acts = h90["by_action"]
    segs = [
        {"text": (f"I checked {n} trades made by ten of the most famous investors "
                  "alive. Buffett. Burry. Ackman. Druckenmiller. If you had copied "
                  "every one of them, you would have done worse than simply buying "
                  "the index. Here is the data."),
         "slide": {"type": "title", "title": "Does Copying Them Work?",
                   "subtitle": f"{n} disclosed trades, measured",
                   "big": "NO"}},
        {"text": ("First, how I measured it. Every fund managing over 100 million "
                  "dollars has to disclose what it owns, 45 days after each quarter "
                  "ends. I took every position these managers opened or increased, "
                  "and measured the stock from the day that filing became public — "
                  "the first day anyone could actually act on it — against the S and "
                  "P 500 over the very same window."),
         "slide": {"type": "text", "heading": "How this was measured",
                   "body": "From the filing date, not the quarter end.\n"
                           "Against the S&P 500, same window.\n"
                           "Median as well as mean.",
                   "footer": f"{n} disclosures · {data['window'][0]} to {data['window'][1]}"}},
        {"text": (f"After 30 days, the typical position was "
                  f"{abs(h30['excess']['median']):.2f} percent "
                  f"{'behind' if h30['excess']['median'] < 0 else 'ahead of'} the index. "
                  "Essentially a wash. But stretch it to 90 days and the picture gets "
                  f"worse: {abs(h90['excess']['median']):.2f} percent "
                  f"{'behind' if h90['excess']['median'] < 0 else 'ahead'}."),
         "slide": {"type": "chart", "name": "01_headline", "caption": "median vs S&P 500"}},
        {"text": (f"Put another way: only {h90['excess']['win_rate']:.1f} percent of "
                  "these positions beat the index over 90 days. That is worse than a "
                  "coin flip."),
         "slide": {"type": "chart", "name": "02_win_rate", "caption": "win rate"}},
        {"text": ("One thing did carry information. When a manager opened a brand new "
                  f"position, the median came in at {acts['new']['median']:+.2f} percent. "
                  "When they merely added to something they already held, "
                  f"{acts['added']['median']:+.2f} percent. The first purchase says more "
                  "than topping up."),
         "slide": {"type": "chart", "name": "04_new_vs_added", "caption": "new vs added"}},
    ]

    beat, lagged = data.get("beat", []), data.get("lagged", [])
    if beat or lagged:
        best = beat[0] if beat else None
        worst = lagged[-1] if lagged else None
        text = "Individually, the results are not what you would expect. "
        if best:
            text += (f"{best['manager']} came out best, "
                     f"{best['median']:+.2f} percent against the index. ")
        if worst:
            text += f"{worst['manager']} came out worst, {worst['median']:+.2f} percent. "
        text += ("But look at the sample sizes before you read much into any single "
                 "name — for some of these managers it is only a couple of dozen trades.")
        segs.append({"text": text,
                     "slide": {"type": "chart", "name": "03_by_manager",
                               "caption": "median 90-day return vs S&P 500"}})

    segs += [
        {"text": ("Now, what this does not prove. " + data.get("caveat", "") +
                  " And these ten managers are on my list because they are famous "
                  "today, which means anyone who blew up along the way is missing "
                  "from it. That bias flatters the result, and the result is still "
                  "this bad."),
         "slide": {"type": "text", "heading": "What this does not prove",
                   "body": "Filings are up to 4 months old.\n"
                           "Survivorship: only managers famous today.\n"
                           "Small samples for some names.",
                   "footer": "The bias flatters the result."}},
        {"text": ("So where does that leave these filings? They are genuinely "
                  "interesting. They tell you what serious people were thinking a "
                  "quarter ago. They are not a shopping list."),
         "slide": {"type": "text", "heading": "Interesting, not actionable",
                   "body": "A record of what they owned.\nNot a buy signal.",
                   "footer": "Do your own research."}},
        {"text": vk.DISCLAIMER + " If you want the weekly breakdown of what Congress "
                                 "is buying, subscribe.",
         "slide": {"type": "text", "heading": "Not financial advice",
                   "body": "Educational only. Do your own research.",
                   "footer": "New breakdown every week"}},
    ]
    return segs


def _say_ticker(ticker: str) -> str:
    """Speak tickers letter by letter so 'NVDA' is not read as a word."""
    return " ".join(ticker.upper())


def _stock_slide_lines(row: dict) -> list[str]:
    lines = []
    n = row["politician_count"]
    lines.append(f"{n} politician{'s' if n > 1 else ''}" + (" · both parties" if row["bipartisan"] else ""))
    lines.append(f"{vk._money(row['amount_low'])} – {vk._money(row['amount_high'])}")
    if row.get("sector"):
        lines.append(row["sector"])
    for name, labels in list((row.get("committees") or {}).items())[:2]:
        lines.append(f"{name}: {', '.join(labels[:2])}")
    sm = row.get("smart_money") or []
    if sm:
        lines.append("Also bought by " + ", ".join(f["manager"] for f in sm[:2]))
    return lines


# ── Slides ────────────────────────────────────────────────────────────────────

def _fig(portrait: bool):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    size = (SHORT_W / 100, SHORT_H / 100) if portrait else (W / 100, H / 100)
    fig = plt.figure(figsize=size, dpi=100, facecolor=vk._BG)
    return plt, fig


def _clip(text: str, max_chars: int) -> str:
    """One line, never wider than the frame."""
    t = str(text or "")
    return t if len(t) <= max_chars else t[:max_chars - 1].rstrip() + "…"


def _fit(text: str, max_chars: int, base_size: int) -> tuple:
    """
    Wrap `text` and shrink the font until it fits the frame.

    Regression: a long centred title ("Who Oversees What They Bought") ran off
    both edges at a fixed font size.
    """
    wrapped = _wrap(text, max_chars)
    longest = max((len(l) for l in wrapped.split("\n")), default=0)
    size = base_size if longest <= max_chars else int(base_size * max_chars / longest)
    return wrapped, max(int(base_size * 0.55), size)


def _wrap(text: str, width: int) -> str:
    """Wrap long lines but keep deliberate line breaks (e.g. one date per row)."""
    import textwrap
    if not text:
        return ""
    out = []
    for line in str(text).split("\n"):
        out.extend(textwrap.wrap(line, width) or [""])
    return "\n".join(out)


REVEAL_SECONDS = 1.4         # how long a chart/slide takes to settle
REVEAL_FPS = 15              # frames generated for that reveal, then held


def _ease(t: float) -> float:
    """Ease-out cubic: fast start, gentle settle. Reads as deliberate, not jerky."""
    return 1 - (1 - t) ** 3


def _chart_funcs(data: dict) -> dict:
    """Animated chart builders for whichever kit this is."""
    if data.get("kind") == "study":
        import study_kit
        return study_kit.CHARTS
    return {"01_congress_buys": vk.chart_congress_buys,
            "02_sectors": vk.chart_sectors,
            "03_fear_greed": vk.chart_fear_greed}


def render_segment_frames(spec: dict, data: dict, workdir: str, idx: int,
                          duration: float, kit_dir: str,
                          portrait: bool = False) -> list[tuple]:
    """
    Frames for one segment as [(png_path, seconds), ...].

    A short animated reveal, then the final frame held for the rest of the
    narration. Only the reveal is rendered frame by frame, so a 12-second
    segment still costs ~20 images rather than 360.
    """
    fmt = "9x16" if portrait else "16x9"
    chart_fn = _chart_funcs(data).get(spec.get("name")) if spec["type"] == "chart" else None
    frames: list[tuple] = []

    if chart_fn is None and spec["type"] == "chart":
        spec = {"type": "text", "heading": spec.get("caption", ""), "body": "", "footer": ""}

    n = max(1, int(REVEAL_SECONDS * REVEAL_FPS))
    reveal = min(REVEAL_SECONDS, max(0.0, duration - 0.4))
    if reveal <= 0:
        n = 1

    for i in range(n):
        p = _ease((i + 1) / n)
        path = os.path.join(workdir, f"f{idx:02d}_{i:03d}.png")
        if chart_fn:
            chart_fn(data, fmt, path, progress=p)
        else:
            render_slide(spec, path, kit_dir, portrait, progress=p)
        frames.append((path, reveal / n if n > 1 else 0.04))

    hold = max(0.04, duration - sum(d for _, d in frames))
    frames.append((frames[-1][0], hold))
    return frames


def render_slide(spec: dict, path: str, kit_dir: str, portrait: bool = False,
                 progress: float = 1.0) -> str:
    """Render one slide to `path`. Chart slides reuse the kit's own PNGs."""
    if spec["type"] == "chart":
        fmt = "9x16" if portrait else "16x9"
        src = os.path.join(kit_dir, "charts", fmt, f"{spec['name']}.png")
        if os.path.exists(src):
            shutil.copyfile(src, path)
            return path
        spec = {"type": "text", "heading": spec.get("caption", ""), "body": "", "footer": ""}

    plt, fig = _fig(portrait)
    scale = 1.35 if portrait else 1.0

    def _a(start: float) -> float:
        """Alpha for an element that begins appearing at `start` of the reveal."""
        if progress >= 1.0:
            return 1.0
        return max(0.0, min(1.0, (progress - start) / max(0.01, 1.0 - start)))

    if spec["type"] == "title":
        title_txt, title_size = _fit(spec["title"], 22, int(86 * scale))
        n_lines = title_txt.count("\n") + 1
        # Push the block apart when the title wraps, or the ticker collides with it.
        y_title = 0.70 if n_lines > 1 else 0.63
        y_big, y_sub = (0.42, 0.26) if n_lines > 1 else (0.45, 0.30)
        fig.text(0.5, y_title, title_txt, color=vk._FG, fontsize=title_size,
                 fontweight="bold", ha="center", va="center", alpha=_a(0.0),
                 linespacing=1.25)
        if spec.get("big"):
            fig.text(0.5, y_big, spec["big"], color=vk._ACCENT,
                     fontsize=int((120 if n_lines > 1 else 140) * scale),
                     fontweight="bold", ha="center", va="center", alpha=_a(0.25))
        fig.text(0.5, y_sub, spec.get("subtitle", ""), color=vk._MUTED,
                 fontsize=int(40 * scale), ha="center", va="center", alpha=_a(0.5))

    elif spec["type"] == "stock":
        fig.text(0.08, 0.80, spec["ticker"], color=vk._FG, fontsize=int(130 * scale),
                 fontweight="bold", ha="left", va="center", alpha=_a(0.0))
        fig.text(0.08, 0.68, _wrap(spec.get("name", ""), 40), color=vk._MUTED,
                 fontsize=int(34 * scale), ha="left", va="center", alpha=_a(0.15))
        # Fit however many lines there are between the title block and the
        # footer: long committee lists used to overrun the frame and collide
        # with the disclaimer.
        lines = [_clip(l, 56) for l in spec.get("lines", [])][:6]
        top_y, bottom_y = 0.55, 0.16
        step = (top_y - bottom_y) / max(len(lines), 1)
        size = int(min(38, 38 * (0.075 / max(step, 0.001)) ** 0.5) * scale)
        y = top_y
        for i, line in enumerate(lines):
            fig.text(0.08, y, vk._esc(line), color=vk._FG, fontsize=size,
                     ha="left", va="center", alpha=_a(0.25 + 0.12 * i))
            y -= step

    else:   # text
        head_txt, head_size = _fit(spec.get("heading", ""), 28, int(70 * scale))
        fig.text(0.08, 0.78, head_txt, color=vk._FG, fontsize=head_size,
                 fontweight="bold", ha="left", va="top", alpha=_a(0.0), linespacing=1.15)
        fig.text(0.08, 0.52, _wrap(vk._esc(spec.get("body", "")), 46), color=vk._FG,
                 fontsize=int(40 * scale), ha="left", va="top", linespacing=1.6, alpha=_a(0.3))
        if spec.get("footer"):
            fig.text(0.08, 0.14, _wrap(spec["footer"], 56), color=vk._MUTED,
                     fontsize=int(28 * scale), ha="left", va="top", alpha=_a(0.6))

    fig.text(0.08, 0.04, "Educational only · not financial advice",
             color=vk._MUTED, fontsize=int(20 * scale), ha="left")
    fig.savefig(path, facecolor=vk._BG)
    plt.close(fig)
    return path


# ── Audio ─────────────────────────────────────────────────────────────────────

def _duration(path: str) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", path], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def synthesize(segments: list[dict], workdir: str, voice: str = DEFAULT_VOICE,
               rate: int = 170) -> list[float]:
    """Speak each segment with macOS `say`; returns per-segment durations."""
    durations = []
    for i, seg in enumerate(segments):
        aiff = os.path.join(workdir, f"seg{i:02d}.aiff")
        wav = os.path.join(workdir, f"seg{i:02d}.wav")
        subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", aiff, seg["text"]],
                       check=True)
        # Pad a short gap so slides do not cut on the last syllable.
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", aiff,
                        "-af", f"apad=pad_dur={GAP_SECONDS}", "-ar", "44100", "-ac", "2", wav],
                       check=True)
        durations.append(_duration(wav))
    return durations


# ── Assembly ──────────────────────────────────────────────────────────────────

def assemble(segments: list[dict], durations: list[float], frames: list[tuple],
             workdir: str, out_path: str) -> str:
    """Mux the animated frames + narration into one MP4."""
    concat_v = os.path.join(workdir, "slides.txt")
    with open(concat_v, "w") as f:
        for img, dur in frames:
            f.write(f"file '{os.path.abspath(img)}'\nduration {dur:.3f}\n")
        f.write(f"file '{os.path.abspath(frames[-1][0])}'\n")   # concat demuxer quirk

    concat_a = os.path.join(workdir, "audio.txt")
    with open(concat_a, "w") as f:
        for i in range(len(segments)):
            f.write(f"file '{os.path.abspath(os.path.join(workdir, f'seg{i:02d}.wav'))}'\n")

    voice_wav = os.path.join(workdir, "voice.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", concat_a, "-c", "copy", voice_wav], check=True)

    subprocess.run(["ffmpeg", "-v", "error", "-y",
                    "-f", "concat", "-safe", "0", "-i", concat_v,
                    "-i", voice_wav,
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-r", "30",
                    "-c:a", "aac", "-b:a", "192k", "-shortest",
                    out_path], check=True)
    return out_path


def caption_text(text: str, tickers: list) -> str:
    """Undo the letter-spacing used for speech, so captions read normally."""
    for tk in sorted(tickers, key=len, reverse=True):
        text = text.replace(" ".join(tk.upper()), tk.upper())
    return text


def write_srt(segments: list[dict], durations: list[float], path: str,
              tickers: list = None) -> str:
    """Caption file — this ffmpeg has no subtitle filter, so upload it alongside."""
    def ts(t):
        h, rem = divmod(t, 3600)
        m, s = divmod(rem, 60)
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int((s % 1) * 1000):03d}"

    lines, start = [], 0.0
    for i, (seg, dur) in enumerate(zip(segments, durations), 1):
        end = start + dur
        lines += [str(i), f"{ts(start)} --> {ts(end)}",
                  caption_text(seg["text"], tickers or []), ""]
        start = end
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


# ── Entry point ───────────────────────────────────────────────────────────────

def latest_kit(root: str = vk.KITS_DIR) -> "str | None":
    if not os.path.isdir(root):
        return None
    kits = sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))
    return os.path.join(root, kits[-1]) if kits else None


def render_kit(kit_dir: str, voice: str = DEFAULT_VOICE, portrait: bool = False,
               progress=None) -> dict:
    """Kit folder in, finished MP4 out."""
    with open(os.path.join(kit_dir, "data.json")) as f:
        data = json.load(f)

    segments = build_narration(data)
    if progress:
        progress(f"{len(segments)} segments")

    workdir = tempfile.mkdtemp(prefix="pq_render_")
    try:
        if progress:
            progress("speaking narration")
        durations = synthesize(segments, workdir, voice=voice)

        if progress:
            progress("animating slides")
        frames: list[tuple] = []
        for i, (seg, dur) in enumerate(zip(segments, durations)):
            frames.extend(render_segment_frames(seg["slide"], data, workdir, i, dur,
                                                kit_dir, portrait))

        suffix = "_short" if portrait else ""
        out_mp4 = os.path.join(kit_dir, f"video{suffix}.mp4")
        tickers = [r["ticker"] for r in data.get("congress", {}).get("top_buys", [])]
        srt = write_srt(segments, durations, os.path.join(kit_dir, f"video{suffix}.srt"),
                        tickers=tickers)
        if progress:
            progress("encoding")
        assemble(segments, durations, frames, workdir, out_mp4)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    return {"video": out_mp4, "srt": srt, "segments": len(segments),
            "seconds": round(sum(durations), 1)}


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    voice = DEFAULT_VOICE
    if "--voice" in argv:
        voice = argv[argv.index("--voice") + 1]
    portrait = "--shorts" in argv

    kit_dir = args[0] if args else latest_kit()
    if not kit_dir or not os.path.isdir(kit_dir):
        print("No kit found. Build one first: the Video Kit page, or ./nightly.sh --video")
        return 1

    print(f"Rendering {kit_dir} with voice {voice}…")
    res = render_kit(kit_dir, voice=voice, portrait=portrait,
                     progress=lambda m: print(f"  {m}…"))
    mins, secs = divmod(int(res["seconds"]), 60)
    print(f"\n  {res['video']}")
    print(f"  {res['segments']} segments · {mins}m {secs}s · captions: {res['srt']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
