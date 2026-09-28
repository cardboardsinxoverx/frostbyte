"""What keeps going wrong: the error journal, grouped into repeating problems.

Evan, 2026-09-28, after a look through errors.jsonl turned up three things
failing on a loop that nobody had seen: the Charts page's analysis lane had
asked the GFS adapter for charts it does not have 938 times in a week, the
Tropical tab's invest shear charts failed every 80 minutes, and the SST
anomaly trio died whenever PSL's server hiccupped. All of it was journalled
(fb_errlog) and none of it was on screen: the journal only leaves the app in
Export Diagnostics, and a background rota's failure has no job card.

So the status bar says when something REPEATS. One failure is weather (a
feed down for a minute); the same failure five times in a day is a bug, or an
outage worth knowing about. This module is the counting, Qt-free so the
tests need no display: the launcher reads the journal on its minute
heartbeat, asks `repeating()`, and shows a link when the answer is not empty.

GROUPING. A journal line is (where, msg). The same problem arrives under
many of both -- ninety-eight chart labels in "analysis: <label>", a storm id
and an exit code in the tropical line, a file:line that moves with every
edit -- so a family is the line with those parts taken out:

    where   "analysis: 700-500 mb Lapse Rate"  -> "analysis"
            "frostbyte_gui.py:24305"            -> "frostbyte_gui.py"
    msg     quoted text -> '…', digits -> #, runs of '…' list items folded;
            a rota's "<rota>: <subject> failed…" line has its subject folded
            -- all of it for a chart name, only the storm or basin after the
            " · " for the Tropical tab's "<product> · <storm>", because two
            products failing are two problems and two storms are not

and the parts that were taken out are counted as the family's VARIANTS, so
the row can say "938x across 98 charts" rather than one line per chart.

Stdlib only.
"""
# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
import datetime as dt
import re

# A family is "repeating" at this many lines inside the window.
MIN_COUNT = 5
WINDOW_S = 24 * 3600
# What counts. NOTE is the journal's own bookkeeping, and REFUSED is a
# standing fact filed once per reason (a row that cannot give a command), not
# something that happened again.
LEVELS = frozenset({"WARNING", "ERROR", "CRASH"})

_WHERE_LINE = re.compile(r":\d+$")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_DIGITS = re.compile(r"\d+")
_LIST = re.compile(r"'…'(?:,\s*'…')+")
_SPACES = re.compile(r"\s+")
# "<rota>: [✘ ]<subject> failed|made nothing …" -- the line every background
# rota files per piece (analysis rota, tropical auto-build, tropical models).
_SUBJECT = re.compile(r"^([^:]{3,40}): (✘ )?(.+?) (failed|made nothing)\b")


def _fold_subject(m):
    subject = m.group(3)
    kept = subject.split(" · ", 1)[0] + " · …" if " · " in subject else "…"
    return f"{m.group(1)}: {m.group(2) or ''}{kept} {m.group(4)}"


def _when(entry):
    """The entry's time as a naive local datetime (fb_errlog writes local
    isoformat), or None for a line with no readable stamp."""
    try:
        return dt.datetime.fromisoformat(str(entry.get("t") or ""))
    except ValueError:
        return None


def family(entry):
    """(key, where_head, pattern, variant) for one journal entry. `key` is
    what two lines of the same problem share; `variant` is what was folded
    out of it (the chart, the storm), so a family can count its items."""
    where = _WHERE_LINE.sub("", str(entry.get("where") or "app")).strip()
    head, _, tail = where.partition(": ")
    head = head.strip() or where
    msg = str(entry.get("msg") or "")
    m = _SUBJECT.match(msg)
    variant = (tail.strip(), m.group(3) if m else "")
    if variant == ("", ""):
        variant = ("", msg)
    pat = _SUBJECT.sub(_fold_subject, msg, count=1)
    pat = _QUOTED.sub("'…'", pat)
    pat = _LIST.sub("'…', …", pat)
    pat = _DIGITS.sub("#", pat)
    pat = _SPACES.sub(" ", pat).strip()[:160]
    return f"{head}\x1f{pat}", head, pat, variant


def repeating(entries, now=None, window_s=WINDOW_S, min_count=MIN_COUNT,
              since=None):
    """The families that repeated: a list of dicts, most frequent first --

        {"key", "where", "pattern", "count", "variants", "first", "last",
         "example"}

    counting only WARNING+ lines inside `window_s` before `now` and, when
    `since` (a datetime) is given, after it -- which is how "I've seen these"
    is told apart from a problem that came back afterward."""
    now = now or dt.datetime.now()
    start = now - dt.timedelta(seconds=window_s)
    if since is not None and since > start:
        start = since
    fams = {}
    for e in entries or ():
        if str(e.get("lvl", "")).upper() not in LEVELS:
            continue
        t = _when(e)
        if t is None or t <= start or t > now + dt.timedelta(minutes=5):
            continue
        key, head, pat, variant = family(e)
        f = fams.get(key)
        if f is None:
            f = fams[key] = {"key": key, "where": head, "pattern": pat,
                             "count": 0, "variants": set(), "first": t,
                             "last": t, "example": e}
        f["count"] += 1
        f["variants"].add(variant)
        if t < f["first"]:
            f["first"] = t
        if t >= f["last"]:
            f["last"], f["example"] = t, e
    out = []
    for f in fams.values():
        if f["count"] < min_count:
            continue
        f["variants"] = len(f["variants"])
        out.append(f)
    out.sort(key=lambda f: (-f["count"], f["where"], f["pattern"]))
    return out


def link_text(fams):
    """The status bar's words for `fams`, or "" when there is nothing."""
    if not fams:
        return ""
    n = len(fams)
    return f"⚠ {n} problem{'s' if n != 1 else ''} repeating"


def describe(fam):
    """One family as the lines a person reads: the headline and the newest
    example's own words."""
    span = fam["last"] - fam["first"]
    hours = span.total_seconds() / 3600.0
    when = (f"over {hours:.0f} h" if hours >= 1.5 else
            f"over {max(1, round(span.total_seconds() / 60))} min")
    head = f"{fam['count']}× {when}"
    if fam["variants"] > 1:
        head += f", {fam['variants']} different items"
    ex = fam["example"]
    return {"headline": head,
            "where": fam["where"],
            "latest": f"{ex.get('t', '')}  [{ex.get('where', '')}]  "
                      f"{ex.get('msg', '')}",
            "detail": str(ex.get("detail") or "")}


def as_text(fams):
    """Every family as plain text, for the dialog's Copy button."""
    if not fams:
        return "Nothing is repeating.\n"
    out = []
    for f in fams:
        d = describe(f)
        out.append(f"{d['headline']} — {d['where']}: {f['pattern']}")
        out.append(f"    latest: {d['latest']}")
        for ln in d["detail"].splitlines()[-6:]:
            out.append(f"        {ln}")
        out.append("")
    return "\n".join(out)
